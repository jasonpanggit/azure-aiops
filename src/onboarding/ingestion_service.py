from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import chain
from pathlib import Path
from typing import Any

from fabric.config import SourceFreshnessThresholds, freshness_source_family
from intelligence.vulnerability.acquisition import (
    AcquisitionFailure,
    AcquisitionFailureCode,
    AcquisitionOutcome,
    AcquisitionSuccess,
    safe_error_summary,
)
from intelligence.vulnerability.workload_inventory import (
    WorkloadDiscoveryFailure,
    WorkloadFailureCode,
    WorkloadProjection,
    WorkloadQueryFailure,
    WorkloadQuerySuccess,
    acquire_workload_inventory,
    activate_workload_partitions,
    workload_workspace_identity,
)
from operations.exposure_metrics import ExposureMetrics
from storage.datasets import DatasetStore as GenerationDatasetStore
from storage.datasets import _validate_source_partitions
from storage.locking import RunLock
from storage.renewing_run import renewing_run_lock

from .azure_clients import (
    AzureCliArgClient,
    AzureMcpClient,
    AzureResourceGraphClient,
    CostQueryResult,
)
from .config import ConnectorConfig
from .defender_normalize import is_container_image_assessment
from .discovery_source import AzureResourceGraphSource, CostActualsSource
from .graph_normalize import Normalizer
from .ingestion_state import StateStore
from .ingestion_storage import DatasetStore
from .inventory_coverage import (
    INVENTORY_COVERAGE_VERSION,
    InventoryCoverageError,
    build_inventory_coverage_proof,
    inventory_history,
    source_partition_key,
    validate_inventory_coverage,
    validate_resource_change_acquisition,
)
from .inventory_read_adapter import InventoryReadAdapter
from .monitor_logs import AzureMonitorLogsClient, validate_workspace_id
from .ontology_metadata import generate_ontology_metadata
from .query_catalog import QueryCatalog, inventory_workspace_query

logger = logging.getLogger(__name__)


def _bind_source_status_tenant(
    rows: Sequence[Mapping[str, Any]], tenant_id: str, subscriptions: Sequence[str],
) -> list[dict[str, Any]]:
    tenant = str(tenant_id or "").strip().casefold()
    if not tenant:
        raise ValueError("Source status connection tenant is required")
    allowed = {str(value).strip().casefold() for value in subscriptions if str(value).strip()}
    bound = []
    for row in rows:
        for field in ("tenant_id", "tenantId"):
            declared = str(row.get(field) or "").strip().casefold()
            if declared and declared != tenant:
                raise ValueError("Source status connection tenant conflicts")
        scope = row.get("requested_scope")
        if scope is not None and not isinstance(scope, Mapping):
            raise ValueError("Source status subscription scope is invalid")
        requested = scope.get("subscription", []) if isinstance(scope, Mapping) else []
        if not isinstance(requested, (list, tuple)) or any(
            not isinstance(value, str) or not value.strip() or value.strip().casefold() not in allowed
            for value in requested
        ):
            raise ValueError("Source status subscription scope conflicts")
        bound.append({**row, "tenant_id": tenant})
    return bound


def _validate_retained_workload_scope(
    manifest: Mapping[str, Any],
    datasets: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    connection_id: str,
    tenant_id: str,
    subscriptions: Sequence[str],
    retained_workspaces: set[tuple[str, str]] | None = None,
) -> None:
    proof = manifest.get("ontologyInventory")
    expected_scope = {value.strip().casefold() for value in subscriptions}

    def matches_scope(value: object) -> bool:
        return (
            isinstance(value, list)
            and all(isinstance(item, str) and item.strip() for item in value)
            and {item.strip().casefold() for item in value} == expected_scope
        )

    if (
        not isinstance(proof, Mapping)
        or not tenant_id.strip()
        or str(proof.get("tenant_id") or "").strip().casefold() != tenant_id.strip().casefold()
        or str(proof.get("connection_id") or "").strip().casefold()
        != connection_id.strip().casefold()
        or not matches_scope(proof.get("subscriptions"))
        or not matches_scope(manifest.get("subscriptions"))
    ):
        raise ValueError("Cannot retain workload evidence from a different or unverified scope")
    expected_connection = (connection_id or "default").strip().casefold()
    expected_tenant = tenant_id.strip().casefold()
    retained_workspaces = retained_workspaces or set()
    workspace_subscriptions: dict[tuple[str, str], str] = {}
    observations: dict[str, Mapping[str, Any]] = {}
    retained_deployments: list[Mapping[str, Any]] = []
    for name, rows in datasets.items():
        for row in rows:
            row_connection = str(row.get("connection_id") or "").strip().casefold()
            row_subscription = str(row.get("subscription_id") or "").strip().casefold()
            row_tenant = str(row.get("tenant_id") or "").strip().casefold()
            workspace_id = row.get("workspace_id")
            try:
                validate_workspace_id(workspace_id if isinstance(workspace_id, str) else "")
            except ValueError as exc:
                raise ValueError("Previous workload evidence has an invalid workspace ID") from exc
            cluster_id = str(row.get("cluster_id") or "")
            cluster_parts = cluster_id.split("/")
            cluster_subscription = (
                cluster_parts[2].strip().casefold()
                if len(cluster_parts) > 2 and cluster_parts[1].casefold() == "subscriptions"
                else ""
            )
            if (
                row_connection != expected_connection
                or row_subscription not in expected_scope
                or row_tenant not in {"system", expected_tenant}
                or (cluster_subscription and cluster_subscription not in expected_scope)
            ):
                raise ValueError("Previous workload evidence conflicts with its connection scope")
            workspace = workload_workspace_identity(row_connection, str(workspace_id))
            if workspace not in retained_workspaces:
                continue
            if name == "exposure/workload_source_checkpoints":
                previous = workspace_subscriptions.setdefault(workspace, row_subscription)
                if previous != row_subscription:
                    raise ValueError("Previous workload workspace subscription conflicts")
            elif name == "exposure/workload_observations":
                observation_id = str(row.get("observation_id") or "")
                if not observation_id or observation_id in observations:
                    raise ValueError("Previous workload observation identity is invalid")
                observations[observation_id] = row
            elif name == "exposure/workload_deployments":
                retained_deployments.append(row)

    def load_provenance(row: Mapping[str, Any]) -> Mapping[str, Any]:
        value = row.get("provenance_json")
        try:
            provenance = json.loads(value) if isinstance(value, str) else value
        except ValueError as exc:
            raise ValueError("Previous workload evidence has unverified scope") from exc
        if not isinstance(provenance, Mapping):
            raise TypeError("Previous workload evidence has unverified scope")
        return provenance

    def verify_observation_scope(row: Mapping[str, Any]) -> None:
        provenance = load_provenance(row)
        workspace = workload_workspace_identity(
            str(row.get("connection_id") or ""), str(row.get("workspace_id") or "")
        )
        workspace_subscription = str(
            provenance.get("workspace_subscription_id") or ""
        ).strip().casefold()
        resource_subscription = str(
            provenance.get("resource_subscription_id") or ""
        ).strip().casefold()
        if (
            workspace_subscription not in expected_scope
            or resource_subscription != str(row.get("subscription_id") or "").strip().casefold()
            or resource_subscription not in expected_scope
            or (
                workspace in workspace_subscriptions
                and workspace_subscription != workspace_subscriptions[workspace]
            )
        ):
            raise ValueError("Previous workload evidence has unverified scope")
        cluster_id = str(row.get("cluster_id") or "")
        if cluster_id:
            parts = cluster_id.split("/")
            if (
                len(parts) < 4
                or parts[0]
                or parts[1].casefold() != "subscriptions"
                or parts[2].strip().casefold() != resource_subscription
            ):
                raise ValueError("Previous workload observation has unverified scope")

    for observation in observations.values():
        verify_observation_scope(observation)
    for deployment in retained_deployments:
        provenance = load_provenance(deployment)
        subscription = str(deployment.get("subscription_id") or "").strip().casefold()
        cluster_parts = str(deployment.get("cluster_id") or "").split("/")
        if (
            len(cluster_parts) < 4
            or cluster_parts[0]
            or cluster_parts[1].casefold() != "subscriptions"
            or cluster_parts[2].strip().casefold() != subscription
        ):
            raise ValueError("Previous workload deployment has unverified scope")
        workspace = workload_workspace_identity(
            str(deployment.get("connection_id") or ""),
            str(deployment.get("workspace_id") or ""),
        )
        for field, family in (
            ("pod_observation_id", "kube_pod_inventory"),
            ("container_observation_id", "container_inventory"),
            ("image_observation_id", "container_image_inventory"),
        ):
            observation = observations.get(str(provenance.get(field) or ""))
            if (
                observation is None
                or observation.get("source_family") != family
                or str(observation.get("subscription_id") or "").strip().casefold()
                != subscription
                or workload_workspace_identity(
                    str(observation.get("connection_id") or ""),
                    str(observation.get("workspace_id") or ""),
                ) != workspace
            ):
                raise ValueError("Previous workload deployment has unverified source evidence")
            if family == "kube_pod_inventory" and (
                str(observation.get("cluster_id") or "").strip().casefold()
                != str(deployment.get("cluster_id") or "").strip().casefold()
                or observation.get("pod_uid") != deployment.get("pod_uid")
            ):
                raise ValueError("Previous workload deployment conflicts with its pod evidence")
            if family != "kube_pod_inventory" and (
                observation.get("image_digest") != deployment.get("image_digest")
            ):
                raise ValueError("Previous workload deployment conflicts with its image evidence")
            if family != "container_image_inventory" and (
                observation.get("container_id") != deployment.get("container_id")
            ):
                raise ValueError("Previous workload deployment conflicts with its container evidence")


@dataclass(frozen=True)
class SourcePartitionProjection:
    """Effective rows and status for independently activated source partitions."""

    rows_by_query: dict[str, list[dict[str, Any]]]
    partition_rows: tuple[dict[str, Any], ...]
    statuses: tuple[dict[str, Any], ...]


def _reject_provider_count_conflict(outcome: AcquisitionOutcome) -> AcquisitionOutcome:
    if not isinstance(outcome, AcquisitionSuccess) or not outcome.paging.provider_count_conflict:
        return outcome
    logger.warning("ARG query %s returned conflicting provider counts", outcome.query_name)
    code = AcquisitionFailureCode.PAGING_INCOMPLETE
    return AcquisitionFailure(
        connection_id=outcome.connection_id,
        query_name=outcome.query_name,
        source_family=outcome.source_family,
        scope=outcome.scope,
        attempted_at=outcome.attempted_at,
        completed_at=outcome.completed_at,
        error_code=code,
        error_summary=safe_error_summary(code),
    )


def _read_verified_previous_partitions(
    store: DatasetStore,
    outcomes: Mapping[str, AcquisitionOutcome],
    *,
    previous_expected: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    generation = store.current_generation()
    if generation is None:
        if previous_expected:
            raise ValueError("Cannot verify the previous discovery generation")
        return [], []
    _, datasets = store.read_verified_generation(
        Path(str(generation)).name,
        required_datasets=(),
        optional_datasets={"exposure/source_partition_rows", "situations/source_status"},
    )
    rows = datasets.get("exposure/source_partition_rows", [])
    statuses = datasets.get("situations/source_status", [])
    failed_keys = {
        source_partition_key(outcome.connection_id, outcome.source_family, outcome.scope)
        for outcome in outcomes.values()
        if isinstance(outcome, AcquisitionFailure)
    }
    _validate_source_partitions({
        "exposure/source_partition_rows": [
            row for row in rows if row.get("partition_key") in failed_keys
        ],
        "situations/source_status": [
            row for row in statuses if row.get("partition_key") in failed_keys
        ],
    })
    return rows, statuses


def activate_source_partitions(
    *,
    outcomes: dict[str, AcquisitionOutcome],
    attempted_generation: str,
    completed_at: str,
    previous_partition_rows: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
    previous_statuses: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
    metrics: ExposureMetrics | None = None,
) -> SourcePartitionProjection:
    """Select each connection/family/scope partition without false clears.

    A partition advances only when every query belonging to that source family
    completed with proven paging. A failed attempt carries its own prior
    effective rows (including a proven healthy-empty partition) or becomes
    unavailable when no last-known-good generation exists.
    """

    grouped: dict[str, list[AcquisitionOutcome]] = {}
    for outcome in outcomes.values():
        key = source_partition_key(
            outcome.connection_id,
            outcome.source_family,
            outcome.scope,
        )
        grouped.setdefault(key, []).append(outcome)

    previous_status_by_key = {
        str(row.get("partition_key") or ""): dict(row)
        for row in previous_statuses
        if row.get("partition_key")
    }
    previous_rows_by_key: dict[str, list[dict[str, Any]]] = {}
    for row in previous_partition_rows:
        key = str(row.get("partition_key") or "")
        if key:
            previous_rows_by_key.setdefault(key, []).append(dict(row))

    effective_rows: list[dict[str, Any]] = []
    statuses: list[dict[str, Any]] = []
    rows_by_query = {name: [] for name in outcomes}
    for partition_key, partition_outcomes in sorted(grouped.items()):
        partition_outcomes.sort(key=lambda item: item.query_name)
        failures = [
            outcome
            for outcome in partition_outcomes
            if isinstance(outcome, AcquisitionFailure)
        ]
        prior_status = previous_status_by_key.get(partition_key)
        prior_rows = previous_rows_by_key.get(partition_key, [])
        has_lkg = bool(
            prior_status
            and prior_status.get("effective_generation")
            and prior_status.get("completeness")
            in {"complete", "healthy-empty", "stale"}
        )

        if not failures:
            successes = [
                outcome
                for outcome in partition_outcomes
                if isinstance(outcome, AcquisitionSuccess)
            ]
            partition_rows: list[dict[str, Any]] = []
            seen_partition_rows: set[tuple[str, str]] = set()
            for outcome in successes:
                for row in outcome.rows:
                    partition_row = _source_partition_row(
                        partition_key=partition_key,
                        outcome=outcome,
                        row=row,
                        effective_generation=attempted_generation,
                    )
                    identity = (
                        str(partition_row["query_name"]),
                        str(partition_row["row_key"]),
                    )
                    if identity in seen_partition_rows:
                        continue
                    seen_partition_rows.add(identity)
                    partition_rows.append(partition_row)
            effective_rows.extend(partition_rows)
            for row in partition_rows:
                rows_by_query.setdefault(str(row["query_name"]), []).append(
                    json.loads(str(row["payload_json"]))
                )
            last_success_at = max(
                _iso(outcome.completed_at) for outcome in successes
            )
            watermark = max(
                (
                    str(outcome.watermark)
                    for outcome in successes
                    if outcome.watermark
                ),
                default="",
            )
            row_count = len(partition_rows)
            statuses.append(
                _source_partition_status(
                    partition_key=partition_key,
                    outcomes=partition_outcomes,
                    attempted_generation=attempted_generation,
                    effective_generation=attempted_generation,
                    completed_at=completed_at,
                    last_success_at=last_success_at,
                    watermark=watermark,
                    row_count=row_count,
                    completeness="healthy-empty" if row_count == 0 else "complete",
                )
            )
            _record_source_partition_metrics(
                metrics,
                source_family=partition_outcomes[0].source_family,
                attempted_rows=row_count,
                effective_rows=row_count,
                previous_effective_rows=int(
                    (prior_status or {}).get("row_count") or len(prior_rows)
                ),
                source_age_seconds=0,
                outcome="succeeded",
                completeness="healthy-empty" if row_count == 0 else "complete",
            )
            continue

        failure = failures[0]
        if has_lkg:
            effective_rows.extend(prior_rows)
            for row in prior_rows:
                rows_by_query.setdefault(str(row["query_name"]), []).append(
                    json.loads(str(row["payload_json"]))
                )
            last_success_at = str(prior_status.get("last_success_at") or "")
            statuses.append(
                _source_partition_status(
                    partition_key=partition_key,
                    outcomes=partition_outcomes,
                    attempted_generation=attempted_generation,
                    effective_generation=str(
                        prior_status.get("effective_generation") or ""
                    ),
                    completed_at=completed_at,
                    last_success_at=last_success_at,
                    watermark=str(prior_status.get("watermark") or ""),
                    row_count=len(prior_rows),
                    completeness="stale",
                    failure=failure,
                    carried_forward_age_seconds=_age_seconds(
                        last_success_at,
                        completed_at,
                    ),
                )
            )
            _record_source_partition_metrics(
                metrics,
                source_family=partition_outcomes[0].source_family,
                attempted_rows=0,
                effective_rows=len(prior_rows),
                previous_effective_rows=int(
                    (prior_status or {}).get("row_count") or len(prior_rows)
                ),
                source_age_seconds=_age_seconds(
                    last_success_at,
                    completed_at,
                ),
                outcome="partial",
                completeness="stale",
            )
            continue

        statuses.append(
            _source_partition_status(
                partition_key=partition_key,
                outcomes=partition_outcomes,
                attempted_generation=attempted_generation,
                effective_generation="",
                completed_at=completed_at,
                last_success_at="",
                watermark="",
                row_count=0,
                completeness="unavailable",
                failure=failure,
            )
        )
        _record_source_partition_metrics(
            metrics,
            source_family=partition_outcomes[0].source_family,
            attempted_rows=0,
            effective_rows=0,
            previous_effective_rows=0,
            source_age_seconds=0,
            outcome="unavailable",
            completeness="unavailable",
        )

    return SourcePartitionProjection(
        rows_by_query=rows_by_query,
        partition_rows=tuple(effective_rows),
        statuses=tuple(statuses),
    )


def _record_source_partition_metrics(
    metrics: ExposureMetrics | None,
    *,
    source_family: str,
    attempted_rows: int,
    effective_rows: int,
    previous_effective_rows: int,
    source_age_seconds: int,
    outcome: str,
    completeness: str,
) -> None:
    if metrics is None or source_family not in {
        "azure_update_manager_missing",
        "defender_subassessment",
        "defender_image",
        "workloads",
        "enrichment",
    }:
        return
    metrics.record_ingestion_cycle(
        source_family=source_family,
        target_kind=(
            "container_image"
            if source_family in {"defender_image", "workloads"}
            else "server"
        ),
        attempted_rows=attempted_rows,
        effective_rows=effective_rows,
        previous_effective_rows=previous_effective_rows,
        source_age_seconds=source_age_seconds,
        outcome=outcome,
        completeness=completeness,
    )


def _record_workload_projection_metrics(
    metrics: ExposureMetrics,
    workload: WorkloadProjection,
    *,
    completed_at: str,
    previous_checkpoints: tuple[dict[str, Any], ...] | list[dict[str, Any]],
) -> None:
    """Emit one aggregate workload cycle without workspace/connection labels."""

    checkpoints = tuple(workload.checkpoints)
    states = {
        str(row.get("completeness") or row.get("status") or "unknown")
        .strip()
        .casefold()
        for row in checkpoints
    }
    if not checkpoints or states == {"unavailable"}:
        outcome = "unavailable"
        completeness = "unavailable"
    elif (
        "unavailable" in states
        or "stale" in states
        or "partial" in states
        or "workspace_discovery_unavailable" in workload.unknown_reasons
    ):
        outcome = "partial"
        completeness = "stale" if states <= {"stale"} else "partial"
    else:
        outcome = "succeeded"
        completeness = (
            "healthy-empty"
            if states == {"healthy-empty"}
            else "complete"
        )
    attempted_rows = sum(
        int(row.get("row_count") or 0)
        for row in checkpoints
        if str(row.get("completeness") or row.get("status") or "")
        in {"complete", "healthy-empty"}
    )
    effective_rows = sum(
        int(row.get("row_count") or 0) for row in checkpoints
    )
    previous_by_key = {
        str(row.get("checkpoint_key") or ""): int(
            row.get("row_count") or 0
        )
        for row in previous_checkpoints
        if row.get("checkpoint_key")
    }
    previous_effective_rows = sum(
        previous_by_key.get(
            str(row.get("checkpoint_key") or ""),
            int(row.get("row_count") or 0),
        )
        for row in checkpoints
    )
    source_age_seconds = max(
        (
            _age_seconds(
                str(row.get("last_success_at") or ""),
                completed_at,
            )
            for row in checkpoints
        ),
        default=0,
    )
    metrics.record_ingestion_cycle(
        source_family="workloads",
        target_kind="container_image",
        attempted_rows=attempted_rows,
        effective_rows=effective_rows,
        previous_effective_rows=previous_effective_rows,
        source_age_seconds=source_age_seconds,
        outcome=outcome,
        completeness=completeness,
    )
    represented = len(workload.deployments)
    unknown = len(workload.unknown_reasons)
    metrics.record_coverage(
        represented=represented,
        total=represented + unknown,
        unknown=unknown,
        target_kind="container_image",
        completeness=completeness,
    )


def _source_partition_row(
    *,
    partition_key: str,
    outcome: AcquisitionSuccess,
    row: Any,
    effective_generation: str,
) -> dict[str, Any]:
    payload_json = json.dumps(
        dict(row),
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    source_id = str(
        row.get("id")
        or row.get("resource_id")
        or row.get("resourceId")
        or hashlib.sha256(payload_json.encode()).hexdigest()
    ).strip().casefold()
    # Some ARG tables (e.g. resourcechanges, subassessments) legitimately
    # return multiple distinct rows sharing the same `id` -- one row per
    # event/finding for that resource, not one row per resource. Folding the
    # full payload hash into the key lets those coexist while still catching
    # genuine duplicates (identical id + identical payload), which is what
    # an unstable ARG page ordering (missing `order by`) can produce.
    payload_hash = hashlib.sha256(payload_json.encode()).hexdigest()
    row_key = hashlib.sha256(
        json.dumps(
            [outcome.query_name, source_id, payload_hash],
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return {
        "partition_key": partition_key,
        "query_name": outcome.query_name,
        "row_key": row_key,
        "payload_json": payload_json,
        "effective_generation": effective_generation,
    }


def _source_partition_status(
    *,
    partition_key: str,
    outcomes: list[AcquisitionOutcome],
    attempted_generation: str,
    effective_generation: str,
    completed_at: str,
    last_success_at: str,
    watermark: str,
    row_count: int,
    completeness: str,
    failure: AcquisitionFailure | None = None,
    carried_forward_age_seconds: int = 0,
) -> dict[str, Any]:
    first = outcomes[0]
    scope = sorted({value for outcome in outcomes for value in outcome.scope})
    versions = sorted(
        {
            str(outcome.sequence).split(":", 1)[0]
            for outcome in outcomes
            if isinstance(outcome, AcquisitionSuccess)
        }
    )
    available = completeness != "unavailable"
    freshness_family = freshness_source_family(first.source_family)
    freshness_threshold = SourceFreshnessThresholds().threshold_for(
        freshness_family
    )
    freshness = _source_freshness(
        last_success_at or watermark,
        completed_at,
        freshness_threshold,
    )
    return {
        "partition_key": partition_key,
        "connection_id": first.connection_id or "default",
        "source_family": first.source_family,
        "run_id": attempted_generation,
        "status": (
            "succeeded"
            if completeness in {"complete", "healthy-empty"}
            else "partial"
            if completeness == "stale"
            else "unavailable"
        ),
        "observed_at": last_success_at,
        "ingested_at": completed_at,
        "watermark": watermark,
        "query_version": ",".join(versions),
        "requested_scope": {"subscription": scope},
        "provider_status": "failed" if failure is not None else "ok",
        "freshness": freshness,
        "availability": "degraded" if completeness == "stale" else "available" if available else "unavailable",
        "quality": "incomplete" if failure is not None else "complete",
        "error": failure.error_summary if failure is not None else "",
        "attempted_generation": attempted_generation,
        "effective_generation": effective_generation,
        "attempted_at": min(_iso(outcome.attempted_at) for outcome in outcomes),
        "last_success_at": last_success_at,
        "row_count": row_count,
        "carried_forward_age_seconds": carried_forward_age_seconds,
        "represented_count": 1 if available else 0,
        "expected_count": 1,
        "completeness": completeness,
        "safe_error_code": failure.error_code.value if failure is not None else "",
        "safe_error_summary": failure.error_summary if failure is not None else "",
        "freshness_threshold_seconds": freshness_threshold,
        "freshness_source_family": freshness_family,
    }


def _age_seconds(earlier: str, later: str) -> int:
    previous = _parse_time(earlier)
    current = _parse_time(later)
    if previous is None or current is None:
        return 0
    return max(0, int((current - previous).total_seconds()))


def _source_freshness(
    observed_at: str,
    reference_at: str,
    threshold_seconds: int,
) -> str:
    observed = _parse_time(observed_at)
    reference = _parse_time(reference_at)
    if observed is None or reference is None:
        return "unknown"
    age_seconds = (reference - observed).total_seconds()
    if age_seconds < 0:
        return "unknown"
    return "fresh" if age_seconds <= threshold_seconds else "stale"


def _workload_defender_rows(
    query_results: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """Return only Defender row families supported by workload matching.

    Assessment acquisition includes recommendation rows for many resource
    types, so reuse the canonical container-image classifier before adding
    those rows. Subassessments remain accepted for providers that expose the
    established ``additionalData.imageDigest`` contract.
    """

    assessments = [
        dict(row)
        for row in query_results.get("defender_assessments", ())
        if is_container_image_assessment(row)
    ]
    subassessments = [
        dict(row)
        for row in query_results.get("defender_subassessments", ())
    ]
    return [*assessments, *subassessments]


class IngestionService:
    def __init__(
        self,
        config: ConnectorConfig,
        source=None,
        clock: Callable[[], datetime] | None = None,
        cost_source: CostActualsSource | None = None,
        logs_client: AzureMonitorLogsClient | None = None,
        inventory_read_port: Any = None,
        metrics: ExposureMetrics | None = None,
    ) -> None:
        self.config = config
        self.clock = clock or (lambda: datetime.now(UTC))
        self.state = StateStore(config.output_dir)
        self.store = DatasetStore(config.output_dir, retain_raw_queries=config.retain_raw_queries)
        self.source = source or AzureResourceGraphSource(
            mcp=AzureMcpClient(
                command_prefix=config.azure_mcp_command,
                timeout=config.command_timeout_seconds,
            ),
            arg=AzureCliArgClient(
                page_size=config.page_size,
                max_pages=config.max_pages,
                timeout=config.command_timeout_seconds,
            ),
            tenant_id=config.tenant_id,
            max_workers=config.max_query_workers,
            management_group_ids=config.management_groups,
        )
        self.cost_source = cost_source
        self.logs_client = logs_client
        # Only required when config.identity_source == "inventory" (Task 3).
        # Left None otherwise -- no runtime behavior changes for the default
        # "arg" source until 08-03's operator-gated cutover explicitly flips it.
        self.inventory_read_port = inventory_read_port
        self.metrics = metrics or ExposureMetrics()

    def run(
        self, *, assert_source_lock_held: Callable[[], None] | None = None
    ) -> dict:
        """Run discovery with a renewable connection lease and optional parent lease."""
        if assert_source_lock_held is not None:
            assert_source_lock_held()
        with renewing_run_lock(RunLock(self.config.output_dir)) as lock:
            if assert_source_lock_held is None:
                return self._run_locked(assert_lock_held=lock.assert_held)

            def assert_locks_held() -> None:
                assert_source_lock_held()
                lock.assert_held()

            return self._run_locked(assert_lock_held=assert_locks_held)

    def _run_locked(self, *, assert_lock_held: Callable[[], None]) -> dict:
        with self.state.fenced(assert_lock_held), self.store.fenced(assert_lock_held):
            return self._run_with_fenced_state(assert_lock_held=assert_lock_held)

    def _run_with_fenced_state(self, *, assert_lock_held: Callable[[], None]) -> dict:
        started = self.clock().astimezone(UTC).replace(microsecond=0)
        previous = self.state.load()
        previous_generation_id = str(previous.get("lastRunId") or "")
        current_generation = self.store.current_generation()
        previous_path = (
            self.store.generation_path(previous_generation_id)
            if previous_generation_id
            else None
        )
        previous_manifest: Mapping[str, Any] | None = None
        pinned_previous_changes: list[dict[str, Any]] | None = None
        if self.store.is_remote:
            predecessor_consistent = (
                previous_path is not None
                and current_generation is not None
                and str(previous_path) == str(current_generation)
            )
            root_has_pointer = self.store.pointer_existed_before_run()
        else:
            predecessor_consistent = (
                previous_path is not None
                and current_generation is not None
                and Path(previous_path).resolve() == Path(current_generation).resolve()
            )
            pointer = Path(self.store.pointer_path)
            current = Path(self.store.current)
            root_has_pointer = (
                pointer.exists() or pointer.is_symlink()
                or current.exists() or current.is_symlink()
            )
        if not previous_generation_id:
            predecessor_consistent = (
                current_generation is None
                and not root_has_pointer
                and not self.state.existed_before_run()
            )
        if predecessor_consistent and previous_generation_id:
            try:
                previous_manifest, previous_datasets = self.store.read_verified_generation(
                    previous_generation_id,
                    required_datasets={"changes/resource_changes"},
                )
                pinned_previous_changes = previous_datasets["changes/resource_changes"]
                if (
                    previous.get("contentHash") != previous_manifest.get("contentHash")
                    or previous.get("watermarkVersion") != 2
                    or previous.get("resourceChangesWatermark")
                    != previous_manifest.get("resourceChangesWatermark")
                    or "resourceChangesWatermark" not in previous_manifest
                ):
                    raise ValueError("previous ingestion state does not match its generation")
            except (OSError, TypeError, ValueError):
                logger.warning(
                    "Previous ingestion generation cannot prove resource change continuity",
                    exc_info=True,
                )
                predecessor_consistent = False
        previous_generation_verified = predecessor_consistent
        watermark_is_current = previous.get("watermarkVersion") == 2
        previous_watermark = previous.get("resourceChangesWatermark") if watermark_is_current else None
        since = _parse_time(previous_watermark)

        subscriptions = list(self.config.subscriptions)
        if not subscriptions:
            # Only fall back to Azure MCP subscription discovery when no
            # subscriptions are pinned in config -- a deployment that pins an
            # explicit subscription list must not have a hard runtime
            # dependency on the azmcp CLI, which is a heavy, fragile native
            # binary (ICU/dbus/msalruntime shared-library requirements) that
            # a scheduled Fabric-triggered run should not need at all.
            discovered = self.source.list_subscriptions()
            subscriptions = [
                str(item.get("subscriptionId") or item.get("id") or "")
                for item in discovered
                if item.get("subscriptionId") or item.get("id")
            ]
        if not subscriptions:
            raise RuntimeError("No Azure subscriptions were returned by Azure MCP")

        previous_history_lineage = ""
        previous_history_ancestors: list[str] = []
        if predecessor_consistent and previous_generation_id:
            try:
                previous_proof = (previous_manifest or {}).get("ontologyInventory")
                if (
                    not isinstance(previous_proof, Mapping)
                    or previous_proof.get("version") != INVENTORY_COVERAGE_VERSION
                    or str(previous_proof.get("connection_id") or "").casefold()
                    != str(self.config.connection_context.get("connection_id") or "").casefold()
                    or str(previous_proof.get("tenant_id") or "").casefold()
                    != self.config.tenant_id.casefold()
                    or sorted(str(value).casefold() for value in previous_proof.get("subscriptions", []))
                    != sorted(str(value).casefold() for value in subscriptions)
                ):
                    raise InventoryCoverageError("inventory_predecessor_scope_conflict")
                previous_history_lineage, previous_history_ancestors = inventory_history(
                    previous_proof, previous_generation_id
                )
                previous_history_ancestors.append(previous_generation_id)
            except (InventoryCoverageError, TypeError):
                logger.warning(
                    "Previous ingestion generation has no valid inventory history",
                    exc_info=True,
                )
                predecessor_consistent = False

        bootstrap = (previous_manifest or {}).get("domainBootstrap")
        history_origin = (previous_manifest or {}).get("domainHistoryOrigin") or bootstrap
        if (
            isinstance(history_origin, Mapping)
            and history_origin.get("kind") == "combined-retained-history"
            and self.config.identity_source != "inventory"
        ):
            raise ValueError("combined_bootstrap_arg_identity_forbidden")
        combined_bootstrap = (
            isinstance(bootstrap, Mapping)
            and bootstrap.get("kind") == "combined-retained-history"
        )
        if combined_bootstrap and since is None:
            since = started - timedelta(days=7) + timedelta(
                minutes=self.config.change_overlap_minutes
            )
        specs = [
            *QueryCatalog(self.config.change_overlap_minutes).build(
                since, include_management_groups=bool(self.config.management_groups)
            ),
            inventory_workspace_query(),
        ]
        if self.config.identity_source == "inventory":
            specs = [spec for spec in specs if spec.name != "resources"]
        # Cost Management is independent of ARG discovery. Overlap both
        # bounded acquisition paths; normalization and publication stay
        # serialized below.
        source = self.source
        arg_client = source.arg if type(source) is AzureResourceGraphSource else None
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="ingestion") as executor:
            query_future = executor.submit(source.fetch, specs, subscriptions)
            cost_future = executor.submit(self._fetch_cost_actuals, subscriptions, started)
            query_results = query_future.result()
            cost_rows, cost_coverage = cost_future.result()
        if self.config.identity_source == "inventory" and set(query_results) - {
            spec.name for spec in specs
        }:
            raise ValueError("Inventory-mode ARG source returned unrequested query outcomes")
        if query_results and all(
            isinstance(value, (AcquisitionSuccess, AcquisitionFailure))
            for value in query_results.values()
        ):
            query_results = {
                name: _reject_provider_count_conflict(outcome)
                for name, outcome in query_results.items()
            }
        change_outcome = query_results.get("resource_changes")
        if (
            self.config.identity_source == "inventory"
            and self.config.connection_context.get("connection_id")
        ):
            if not all(
                isinstance(value, (AcquisitionSuccess, AcquisitionFailure))
                for value in query_results.values()
            ):
                raise ValueError("Inventory-mode ARG source requires typed query outcomes")
            try:
                validate_resource_change_acquisition(
                    change_outcome,
                    spec=next(spec for spec in specs if spec.name == "resource_changes"),
                    connection_id=str(self.config.connection_context.get("connection_id") or ""),
                    tenant_id=self.config.tenant_id,
                    subscription_id=subscriptions[0] if len(subscriptions) == 1 else "",
                    now=self.clock(),
                )
            except InventoryCoverageError as exc:
                if combined_bootstrap:
                    raise InventoryCoverageError("combined_bootstrap_change_scan_unproved") from exc
                spec = next(spec for spec in specs if spec.name == "resource_changes")
                if (
                    not isinstance(change_outcome, (AcquisitionSuccess, AcquisitionFailure))
                    or change_outcome.query_name != spec.name
                    or change_outcome.source_family != (spec.source_family or spec.name)
                    or change_outcome.connection_id.casefold()
                    != str(self.config.connection_context["connection_id"]).casefold()
                    or sorted(value.casefold() for value in change_outcome.scope)
                    != sorted(value.casefold() for value in subscriptions)
                ):
                    raise ValueError("change_query_outcome_scope_unproved") from exc
                code = (
                    change_outcome.error_code
                    if isinstance(change_outcome, AcquisitionFailure)
                    else (
                        AcquisitionFailureCode.MALFORMED_RESPONSE
                        if str(exc) == "change_query_row_invalid"
                        else AcquisitionFailureCode.PAGING_INCOMPLETE
                    )
                )
                change_outcome = AcquisitionFailure(
                    connection_id=str(self.config.connection_context.get("connection_id") or ""),
                    query_name=spec.name,
                    source_family=spec.source_family or spec.name,
                    scope=tuple(sorted(subscriptions)),
                    attempted_at=change_outcome.attempted_at,
                    completed_at=change_outcome.completed_at,
                    error_code=code,
                    error_summary=safe_error_summary(code),
                )
                query_results["resource_changes"] = change_outcome
            if combined_bootstrap:
                source_started = _parse_time(bootstrap.get("source_started_at"))
                if (
                    previous_watermark is not None
                    or not predecessor_consistent
                    or source_started is None
                    or not isinstance(change_outcome, AcquisitionSuccess)
                    or source_started <= (
                        change_outcome.completed_at - timedelta(days=7) + timedelta(minutes=5)
                    )
                ):
                    raise InventoryCoverageError("combined_bootstrap_overlap_unproved")
        completed_dt = self.clock()
        completed_at = _iso(completed_dt)
        run_id = str(uuid.uuid4())
        cost_coverage["generation_id"] = run_id
        inventory_coverage = build_inventory_coverage_proof(
            specs=specs,
            outcomes=query_results,
            connection_id=str(self.config.connection_context.get("connection_id") or ""),
            tenant_id=self.config.tenant_id,
            subscriptions=sorted(subscriptions),
            generation_id=run_id,
            previous_generation_id=previous_generation_id,
            predecessor_consistent=predecessor_consistent,
            history_lineage_id=(
                previous_history_lineage if previous_generation_id else run_id
            ),
            history_ancestors=previous_history_ancestors,
            identity_source=self.config.identity_source,
            cost=cost_coverage,
            include_arg_query_execution=(
                self.source is source
                and type(source) is AzureResourceGraphSource
                and type(arg_client) is AzureResourceGraphClient
                and source.arg is arg_client
            ),
        )
        source_projection: SourcePartitionProjection | None = None
        workload_discovery_complete = True
        workload_discovery_outcome: AcquisitionOutcome | None = None
        if query_results and all(
            isinstance(value, (AcquisitionSuccess, AcquisitionFailure))
            for value in query_results.values()
        ):
            workload_discovery_outcome = query_results.get(
                "inventory_log_analytics_workspaces"
            )
            workload_discovery_complete = isinstance(
                workload_discovery_outcome, AcquisitionSuccess
            )
            acquisition_completed = max(
                [started, *(outcome.completed_at for outcome in query_results.values())]
            )
            if any(isinstance(value, AcquisitionFailure) for value in query_results.values()):
                previous_partition_rows, previous_statuses = _read_verified_previous_partitions(
                    self.store,
                    query_results,
                    previous_expected=bool(
                        current_generation is not None or root_has_pointer or previous_generation_id
                    ),
                )
            else:
                previous_partition_rows = self.store.read_dataset(
                    "exposure/source_partition_rows"
                )
                previous_statuses = self.store.read_dataset("situations/source_status")
            source_projection = activate_source_partitions(
                outcomes=query_results,
                attempted_generation=run_id,
                completed_at=_iso(acquisition_completed),
                previous_partition_rows=previous_partition_rows,
                previous_statuses=previous_statuses,
                metrics=self.metrics,
            )
            query_results = source_projection.rows_by_query
        for spec in specs:
            for row in query_results.get(spec.name, []):
                row.setdefault("query_version", spec.version)
                row.setdefault("requested_scope", {"subscription": sorted(subscriptions)})
                row.setdefault("provider_status", "ok")
        previous_changes = (
            pinned_previous_changes
            if pinned_previous_changes is not None
            else self.store.read_dataset("changes/resource_changes")
        )
        normalization_payload = dict(query_results)
        identity_scan: dict[str, Any] | None = None
        if self.config.identity_source == "inventory":
            identity_scan = {}
            # The normalizer's arg:Resources label identifies the original
            # provider table; acquisition provenance is recorded by the scan.
            normalization_payload["resources"] = self._identity_rows_from_inventory(
                subscriptions, scan_metadata=identity_scan
            )["resources"]
            inventory_coverage["identity_scan"] = identity_scan
        prior_changes_for_normalization = previous_changes
        if self.config.identity_source == "inventory":
            prior_changes_for_normalization = []
            for row in previous_changes:
                properties = dict(row.get("properties") or {})
                attributes = dict(properties.get("changeAttributes") or {})
                if row.get("changedAt"):
                    attributes["timestamp"] = row["changedAt"]
                if row.get("targetResourceId"):
                    properties["targetResourceId"] = row["targetResourceId"]
                if row.get("changeType"):
                    properties["changeType"] = row["changeType"]
                properties["changeAttributes"] = attributes
                prior_changes_for_normalization.append({**row, "properties": properties})
        normalization_payload["resource_changes"] = _merge_changes(
            prior_changes_for_normalization,
            query_results.get("resource_changes", []),
        )
        if self.config.tenant_id:
            for row in cost_rows:
                declared_tenant = str(row.get("tenantId") or "").strip()
                if declared_tenant and declared_tenant.casefold() != self.config.tenant_id.casefold():
                    raise ValueError("Cost actual tenant conflicts with connection")
                row["tenantId"] = self.config.tenant_id
        normalization_payload["cost_actuals"] = cost_rows
        previous_workload_checkpoints = self.store.read_dataset(
            "exposure/workload_source_checkpoints"
        )
        previous_workload_observations = self.store.read_dataset(
            "exposure/workload_observations"
        )
        previous_workload_deployments = self.store.read_dataset(
            "exposure/workload_deployments"
        )
        connection_id = str(
            self.config.connection_context.get("connection_id") or "default"
        )
        workload_workspaces = query_results.get("inventory_log_analytics_workspaces", [])
        if not workload_discovery_complete and workload_workspaces:
            if (
                not previous_generation_verified
                or previous_manifest is None
                or not isinstance(workload_discovery_outcome, AcquisitionFailure)
            ):
                raise ValueError("Cannot verify stale workspace discovery")
            verified_manifest, prior_discovery = self.store.read_verified_generation(
                previous_generation_id,
                required_datasets={
                    "exposure/source_partition_rows",
                    "situations/source_status",
                },
            )
            if verified_manifest.get("integrityHash") != previous_manifest.get("integrityHash"):
                raise ValueError("Previous workspace discovery changed during ingestion")
            _validate_retained_workload_scope(
                verified_manifest,
                {},
                connection_id=str(self.config.connection_context.get("connection_id") or ""),
                tenant_id=self.config.tenant_id,
                subscriptions=subscriptions,
            )
            _bind_source_status_tenant(
                [
                    row
                    for row in prior_discovery["situations/source_status"]
                    if row.get("source_family") == "log_analytics_workspace_discovery"
                ],
                self.config.tenant_id,
                subscriptions,
            )
            verified_discovery = activate_source_partitions(
                outcomes={"inventory_log_analytics_workspaces": workload_discovery_outcome},
                attempted_generation=run_id,
                completed_at=completed_at,
                previous_partition_rows=prior_discovery["exposure/source_partition_rows"],
                previous_statuses=prior_discovery["situations/source_status"],
            )
            workload_workspaces = verified_discovery.rows_by_query.get(
                "inventory_log_analytics_workspaces", []
            )
        workload_outcomes = acquire_workload_inventory(
            logs_client=self.logs_client,
            connection_id=connection_id,
            discovered_workspaces=workload_workspaces,
            subscriptions=subscriptions,
            discovery_complete=workload_discovery_complete,
            tenant_id=self.config.tenant_id or "system",
            clock=lambda: completed_dt,
        )
        previous_workspace_ids = {
            workload_workspace_identity(
                str(row.get("connection_id") or ""),
                str(row.get("workspace_id") or ""),
            )
            for row in chain(
                previous_workload_checkpoints,
                previous_workload_observations,
                previous_workload_deployments,
            )
            if str(row.get("connection_id") or "").strip().casefold()
            == connection_id.strip().casefold()
            and str(row.get("workspace_id") or "").strip()
        }
        attempted_workspace_ids = {
            workload_workspace_identity(outcome.connection_id, outcome.workspace_id)
            for outcome in workload_outcomes
            if not isinstance(outcome, WorkloadDiscoveryFailure)
        }
        if previous_workspace_ids - attempted_workspace_ids and not any(
            isinstance(outcome, WorkloadDiscoveryFailure) for outcome in workload_outcomes
        ):
            workload_outcomes = (
                *workload_outcomes,
                WorkloadDiscoveryFailure(
                    connection_id=connection_id,
                    attempted_at=completed_at,
                    completed_at=completed_at,
                    error_code=WorkloadFailureCode.PROVIDER_UNAVAILABLE,
                    error_summary="A previous workspace was not confirmed by discovery.",
                    tenant_id=self.config.tenant_id or "system",
                ),
            )
        discovery_incomplete = any(
            isinstance(outcome, WorkloadDiscoveryFailure) for outcome in workload_outcomes
        )
        if discovery_incomplete:
            logger.warning(
                "Container Insights workspace discovery is incomplete; "
                "retaining eligible prior evidence as stale"
            )
        retained_workspaces = (
            previous_workspace_ids - attempted_workspace_ids
            if discovery_incomplete else set()
        )
        retained_workspaces.update(
            workload_workspace_identity(outcome.connection_id, outcome.workspace_id)
            for outcome in workload_outcomes
            if (
                isinstance(outcome, WorkloadQueryFailure)
                or (
                    isinstance(outcome, WorkloadQuerySuccess)
                    and outcome.scope_incomplete
                )
            )
            and workload_workspace_identity(outcome.connection_id, outcome.workspace_id)
            in previous_workspace_ids
        )
        if any(
            isinstance(outcome, WorkloadQuerySuccess) and outcome.scope_incomplete
            for outcome in workload_outcomes
        ):
            logger.warning(
                "Container Insights includes rows with unverified subscription scope"
            )
        if (
            discovery_incomplete
            or retained_workspaces
        ) and (
            previous_workload_checkpoints
            or previous_workload_observations
            or previous_workload_deployments
        ):
            if not previous_generation_verified or previous_manifest is None:
                raise ValueError("Cannot verify the previous workload generation")
            verified_manifest, prior = self.store.read_verified_generation(
                previous_generation_id,
                required_datasets={
                    "exposure/workload_observations",
                    "exposure/workload_deployments",
                    "exposure/workload_source_checkpoints",
                },
            )
            if verified_manifest.get("integrityHash") != previous_manifest.get("integrityHash"):
                raise ValueError("Previous workload generation changed during ingestion")
            _validate_retained_workload_scope(
                verified_manifest,
                prior,
                connection_id=str(self.config.connection_context.get("connection_id") or ""),
                tenant_id=self.config.tenant_id,
                subscriptions=subscriptions,
                retained_workspaces=retained_workspaces,
            )
            previous_workload_observations = prior["exposure/workload_observations"]
            previous_workload_deployments = prior["exposure/workload_deployments"]
            previous_workload_checkpoints = prior["exposure/workload_source_checkpoints"]
        workload = (
            activate_workload_partitions(
                outcomes=workload_outcomes,
                tenant_id=self.config.tenant_id,
                defender_rows=_workload_defender_rows(query_results),
                attempted_generation=run_id,
                completed_at=completed_at,
                previous_observations=previous_workload_observations,
                previous_deployments=previous_workload_deployments,
                previous_checkpoints=previous_workload_checkpoints,
            )
            if workload_outcomes
            else WorkloadProjection(
                observations=tuple(previous_workload_observations),
                deployments=tuple(previous_workload_deployments),
                checkpoints=tuple(previous_workload_checkpoints),
                unknown_reasons=("workspace_discovery_unavailable",),
            )
        )
        _record_workload_projection_metrics(
            self.metrics,
            workload,
            completed_at=completed_at,
            previous_checkpoints=previous_workload_checkpoints,
        )
        graph = Normalizer(self.config.connection_context).normalize(
            normalization_payload,
            started,
            run_id=run_id,
            requested_scope={"subscription": sorted(subscriptions)},
        )
        if self.config.identity_source == "inventory":
            fresh_ids = {
                str(row.get("id") or "").strip().casefold()
                for row in (
                    change_outcome.rows if isinstance(change_outcome, AcquisitionSuccess) else ()
                )
                if row.get("id")
            }
            retained = {
                str(row.get("id") or "").strip().casefold(): row
                for row in previous_changes
                if row.get("id") and str(row["id"]).strip().casefold() not in fresh_ids
            }
            graph.changes = [
                retained.get(str(row.get("id") or "").strip().casefold(), row)
                for row in graph.changes
            ]
        if source_projection is not None:
            partition_families = {
                str(row["source_family"]) for row in source_projection.statuses
            }
            partition_queries = set(source_projection.rows_by_query)
            graph.source_status = [
                row
                for row in graph.source_status
                if str(row.get("source_family") or "")
                not in partition_families | partition_queries
            ]
            graph.source_status.extend(
                dict(row) for row in source_projection.statuses
            )
        if identity_scan is not None:
            graph.source_status.append({
                "source_family": "inventory_identity_scan",
                "run_id": run_id,
                "status": "succeeded",
                "observed_at": completed_at,
                "ingested_at": completed_at,
                "query_version": "inventory-scan/v1",
                "requested_scope": {"subscription": sorted(subscriptions)},
                "provider_status": "ok",
                "availability": "available",
                "freshness": "unknown",
                "quality": "unknown",
                "scan_generation_id": identity_scan["generation_id"],
                "scan_row_count": identity_scan["row_count"],
            })
        if self.config.tenant_id or self.config.connection_context.get("connection_id"):
            graph.source_status = _bind_source_status_tenant(
                graph.source_status, self.config.tenant_id, subscriptions,
            )
        _preserve_created_timestamps(graph, self.store)
        _preserve_source_watermarks(graph, self.store)
        change_watermark = _max_change_watermark(previous_watermark, graph.changes)
        if (
            self.config.connection_context.get("connection_id")
            and self.config.identity_source == "inventory"
        ):
            try:
                if not predecessor_consistent:
                    raise InventoryCoverageError("change_predecessor_unproved")
                change_candidates = validate_resource_change_acquisition(
                    change_outcome,
                    spec=next(spec for spec in specs if spec.name == "resource_changes"),
                    connection_id=str(self.config.connection_context["connection_id"]),
                    tenant_id=self.config.tenant_id,
                    subscription_id=subscriptions[0] if len(subscriptions) == 1 else "",
                    now=completed_dt,
                )
                change_watermark = _max_change_watermark(previous_watermark, change_candidates)
            except InventoryCoverageError as exc:
                logger.warning(
                    "Change acquisition is unproved; retaining change watermark: %s",
                    str(exc).partition(":")[0],
                )
                change_watermark = previous_watermark
        elif self.config.identity_source == "inventory":
            change_watermark = previous_watermark
        elif self.config.connection_context.get("connection_id"):
            try:
                validate_inventory_coverage(
                    manifest={
                        "runId": run_id,
                        "startedAt": completed_at,
                        "subscriptions": sorted(subscriptions),
                        "ontologyInventory": inventory_coverage,
                    },
                    source_datasets={
                        "situations/source_status": graph.source_status,
                        "exposure/source_partition_rows": (
                            list(source_projection.partition_rows)
                            if source_projection is not None else []
                        ),
                        "entities/CostActual": graph.entities.get("CostActual", []),
                    },
                    connection_id=str(self.config.connection_context["connection_id"]),
                    tenant_id=self.config.tenant_id,
                    subscription_id=subscriptions[0] if len(subscriptions) == 1 else "",
                    observed_at=completed_dt,
                    now=completed_dt,
                )
            except InventoryCoverageError as exc:
                logger.warning(
                    "Inventory coverage is unproved; retaining change watermark: %s",
                    str(exc).partition(":")[0],
                )
                change_watermark = previous_watermark
        assert_lock_held()
        manifest = self._publish_generation(
            graph,
            query_results,
            {
                "runId": run_id,
                "startedAt": _iso(started),
                "completedAt": completed_at,
                "subscriptions": sorted(subscriptions),
                "queryVersion": "1.0.0",
                "status": "completed",
                "ontologyInventory": inventory_coverage,
                "resourceChangesWatermark": change_watermark,
                **(
                    {"domainHistoryOrigin": dict(history_origin)}
                    if isinstance(history_origin, Mapping) else {}
                ),
            },
            workload=workload,
            source_partition_rows=(
                source_projection.partition_rows
                if source_projection is not None
                else tuple(
                    self.store.read_dataset("exposure/source_partition_rows")
                )
            ),
            assert_lock_held=assert_lock_held,
        )
        assert_lock_held()
        self.state.save(
            {
                "lastSuccessfulRun": _iso(started),
                "resourceChangesWatermark": change_watermark,
                "watermarkVersion": 2,
                "lastRunId": run_id,
                "contentHash": manifest["contentHash"],
                "subscriptions": sorted(subscriptions),
            }
        )
        return manifest

    def _publish_generation(
        self,
        graph: Any,
        query_results: dict[str, list[dict]],
        run_metadata: dict[str, Any],
        *,
        workload: WorkloadProjection,
        source_partition_rows: tuple[dict[str, Any], ...] = (),
        assert_lock_held: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Publish graph and workload products behind one generation pointer."""

        datasets: dict[str, list[dict]] = {
            **{
                f"entities/{entity_type}": rows
                for entity_type, rows in graph.entities.items()
            },
            "relationships/relationships": graph.relationships,
            "changes/resource_changes": graph.changes,
            "exposure/workload_observations": list(workload.observations),
            "exposure/workload_deployments": list(workload.deployments),
            "exposure/workload_source_checkpoints": list(workload.checkpoints),
            "exposure/source_partition_rows": list(source_partition_rows),
        }
        for collection in (
            "situations",
            "evidence",
            "links",
            "audit_events",
            "source_status",
        ):
            rows = getattr(graph, collection, None)
            if rows is not None:
                datasets[f"situations/{collection}"] = list(rows)
        return GenerationDatasetStore.publish(
            self.store,
            datasets,
            query_results,
            run_metadata,
            ontology=generate_ontology_metadata(graph.entities),
            assert_lock_held=assert_lock_held,
        )

    def _identity_rows_from_inventory(
        self, subscriptions: list[str], *, scan_metadata: dict[str, Any] | None = None
    ) -> dict[str, list[dict]]:
        """Translate a complete inventory scan for resource identity normalization.

        Derived containment is returned for compatibility, but ingestion keeps
        the authoritative ResourceContainers query instead.
        """
        if self.inventory_read_port is None:
            raise RuntimeError(
                "identity_source='inventory' requires an inventory_read_port to be configured"
            )
        from api.scope import Scope

        scope = Scope.from_mapping({"subscription": sorted(subscriptions)})
        adapter = InventoryReadAdapter(self.inventory_read_port)
        resource_rows: list[dict[str, Any]] = []
        generation = ""
        for batch in adapter.iter_scan_batches(scope):
            generation = batch.generation_id
            resource_rows.extend(batch.resources)
        from intelligence.inventory.query_adapter import InventoryQueryUnavailableError

        allowed = {value.strip().casefold() for value in subscriptions}
        tenant = str(getattr(getattr(self, "config", None), "tenant_id", "") or "").strip().casefold()
        for row in resource_rows:
            if (
                any(
                    not isinstance(row.get(field), str) or not row[field].strip()
                    for field in ("resource_id", "resource_name", "resource_type", "subscription_id", "tenant_id")
                )
                or row["tenant_id"].strip().casefold() == "unknown"
                or any(
                    field not in row or not (row[field] is None or isinstance(row[field], dict))
                    for field in ("tags", "properties")
                )
                or any(not isinstance(row.get(field), str) for field in ("resource_group", "location"))
            ):
                raise InventoryQueryUnavailableError("inventory identity payload is incomplete")
            resource_parts = row["resource_id"].split("/")
            if (
                row["subscription_id"].strip().casefold() not in allowed
                or (tenant and row["tenant_id"].strip().casefold() != tenant)
                or (
                    len(resource_parts) > 2
                    and resource_parts[1].casefold() == "subscriptions"
                    and resource_parts[2].casefold() != row["subscription_id"].strip().casefold()
                )
            ):
                raise InventoryQueryUnavailableError("inventory identity payload is outside scope")
        containment_rows = adapter.containment_from_resources(resource_rows)
        if scan_metadata is not None:
            scan_metadata.update({
                "source": "inventory_scan",
                "generation_id": generation,
                "scope": {"subscription": sorted(subscriptions)},
                "row_count": len(resource_rows),
                "complete": True,
            })
        return InventoryReadAdapter.to_arg_rows(containment_rows, resource_rows)

    def _fetch_cost_actuals(
        self, subscriptions: list[str], started: datetime
    ) -> tuple[list[dict], dict[str, Any]]:
        """Fetch Cost Management actuals as a best-effort side channel.

        Cost Management is a distinct Azure API with its own throughput limits
        and failure modes; it is not part of Azure Resource Graph discovery.
        Ingestion can continue after a failure, but ontology publication must
        distinguish that failure from a successfully observed empty partition.
        """
        proof: dict[str, Any] = {
            "scope": sorted(subscriptions),
            "completed_scope": [],
            "failed_scope": [],
            "verified_scope": [],
            "retry_not_before": "",
            "retry_delay_invalid": False,
            "row_count": 0,
            "window_start": (
                started.date() - self.config.cost_management_lookback + timedelta(days=1)
            ).isoformat(),
            "window_end": started.date().isoformat(),
            "status": "disabled" if not self.config.cost_management_enabled else "unavailable",
        }
        if not self.config.cost_management_enabled or self.cost_source is None:
            return [], proof
        try:
            fetch_with_status = getattr(self.cost_source, "fetch_with_status", None)
            if not callable(fetch_with_status):
                rows = self.cost_source.fetch(
                    subscriptions, end=started, lookback=self.config.cost_management_lookback
                )
                proof.update(status="unproved", row_count=len(rows))
                return rows, proof
            result = fetch_with_status(
                subscriptions, end=started, lookback=self.config.cost_management_lookback
            )
            if not isinstance(result, CostQueryResult):
                raise TypeError("Cost Management returned invalid completion evidence")
            rows = list(result.rows)
            proof.update(
                completed_scope=list(result.completed_subscriptions),
                failed_scope=list(result.failed_subscriptions),
                verified_scope=list(result.verified_subscriptions),
                retry_not_before=(
                    result.retry_not_before.isoformat()
                    if result.retry_not_before is not None
                    else ""
                ),
                retry_delay_invalid=result.retry_delay_invalid,
                row_count=len(rows),
                status=(
                    "partial"
                    if result.failed_subscriptions
                    else "complete"
                    if rows
                    else "healthy-empty"
                ),
            )
            return rows, proof
        except Exception:
            logger.warning(
                "Cost Management fetch failed; continuing discovery without cost actuals",
                exc_info=True,
            )
            return [], proof


def _merge_changes(previous: list[dict], current: list[dict]) -> list[dict]:
    merged: dict[str, dict] = {}
    for index, row in enumerate([*previous, *current]):
        row_id = str(row.get("id") or "").strip().lower()
        if not row_id and str(row.get("status") or "").casefold() in {"failed", "unavailable"}:
            row_id = f"__provider_failure__{index}"
        if row_id:
            merged[row_id] = row
    return list(merged.values())


def _preserve_created_timestamps(graph, store: DatasetStore) -> None:
    prior_evidence = {
        row.get("evidence_id"): row for row in store.read_dataset("situations/evidence")
    }
    for evidence in graph.evidence:
        previous = prior_evidence.get(evidence.get("evidence_id"))
        if previous and previous.get("ingested_at"):
            evidence["ingested_at"] = previous["ingested_at"]
    evidence_times = {
        row.get("evidence_id"): row.get("ingested_at")
        for row in graph.evidence
        if row.get("evidence_id")
    }
    for event in graph.audit_events:
        if event.get("action") == "evidence.ingested":
            evidence_ids = event.get("evidence_ids") or []
            if evidence_ids and evidence_ids[0] in evidence_times:
                event["timestamp"] = evidence_times[evidence_ids[0]]
    for entity_type, entities in graph.entities.items():
        prior = {row.get("id"): row for row in store.read_dataset(f"entities/{entity_type}")}
        for entity in entities:
            previous = prior.get(entity.get("id"))
            if previous and previous.get("createdTimestamp"):
                entity["createdTimestamp"] = previous["createdTimestamp"]
    prior_edges = {
        row.get("relationshipId"): row
        for row in store.read_dataset("relationships/relationships")
    }
    for edge in graph.relationships:
        previous = prior_edges.get(edge.get("relationshipId"))
        if previous and previous.get("createdTimestamp"):
            edge["createdTimestamp"] = previous["createdTimestamp"]


def _preserve_source_watermarks(graph, store: DatasetStore) -> None:
    previous = {
        row.get("partition_key") or row.get("source_family"): row
        for row in store.read_dataset("situations/source_status")
    }
    for status in graph.source_status:
        if status.get("completeness") in {"stale", "unavailable"}:
            continue
        if status.get("status") != "succeeded":
            status["watermark"] = ""
            continue
        key = status.get("partition_key") or status.get("source_family")
        old = str(previous.get(key, {}).get("watermark") or "")
        current = str(status.get("watermark") or "")
        if old and (not current or old > current):
            status["watermark"] = old


def _max_change_watermark(previous: str | None, changes: list[dict]) -> str | None:
    candidates = [value for value in [previous, *(row.get("changedAt") for row in changes)] if value]
    if not candidates:
        return None
    parsed = [(_parse_time(str(value)), str(value)) for value in candidates]
    valid = [(stamp, value) for stamp, value in parsed if stamp is not None]
    if not valid:
        return previous
    return _iso(max(stamp for stamp, _ in valid))


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
