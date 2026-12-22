"""Authoritative Container Insights workload-to-digest evidence.

Defender for Cloud owns vulnerability identity at the immutable image digest.
Container Insights may prove where that digest was observed, but mutable tags,
repositories, cluster discovery, and resource names never prove deployment.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from itertools import chain
from typing import Any

from onboarding.monitor_logs import validate_workspace_id

WORKLOAD_CONTRACT_VERSION = "1.0.0"
WORKLOAD_CHECKPOINT_KEY_VERSION = "1"
WORKLOAD_OBSERVATION_WINDOW_SECONDS = 15 * 60

WORKLOAD_QUERY_FAMILIES = (
    "kube_pod_inventory",
    "container_inventory",
    "container_image_inventory",
)
WORKLOAD_QUERY_TABLES = {
    "kube_pod_inventory": "KubePodInventory",
    "container_inventory": "ContainerInventory",
    "container_image_inventory": "ContainerImageInventory",
}
WORKLOAD_QUERY_VERSIONS = {
    family: f"container-insights-{family.replace('_', '-')}-v1"
    for family in WORKLOAD_QUERY_FAMILIES
}

_DIGEST = re.compile(r"(?:^|@)(sha256:[0-9a-f]{64})$", re.IGNORECASE)
_SUBSCRIPTION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class WorkloadFailureCode(StrEnum):
    AUTHORIZATION_FAILED = "authorization_failed"
    PROVIDER_TIMEOUT = "provider_timeout"
    MALFORMED_RESPONSE = "malformed_response"
    PROVIDER_UNAVAILABLE = "provider_unavailable"


@dataclass(frozen=True)
class WorkloadQuerySuccess:
    connection_id: str
    workspace_id: str
    subscription_id: str
    source_family: str
    source_table: str
    query_version: str
    attempted_at: str
    completed_at: str
    rows: tuple[Mapping[str, Any], ...]
    allowed_subscriptions: tuple[str, ...] = ()
    scope_incomplete: bool = False
    tenant_id: str = "system"

    @property
    def healthy_empty(self) -> bool:
        return not self.rows and not self.scope_incomplete


@dataclass(frozen=True)
class WorkloadQueryFailure:
    connection_id: str
    workspace_id: str
    subscription_id: str
    source_family: str
    source_table: str
    query_version: str
    attempted_at: str
    completed_at: str
    error_code: WorkloadFailureCode
    error_summary: str
    tenant_id: str = "system"


WorkloadQueryOutcome = WorkloadQuerySuccess | WorkloadQueryFailure


@dataclass(frozen=True)
class WorkloadDiscoveryFailure:
    """A workspace discovery failure that does not identify a workspace."""

    connection_id: str
    attempted_at: str
    completed_at: str
    error_code: WorkloadFailureCode
    error_summary: str
    tenant_id: str = "system"


WorkloadAcquisitionOutcome = WorkloadQueryOutcome | WorkloadDiscoveryFailure


@dataclass(frozen=True)
class WorkloadDigestMatch:
    matched: bool
    digest: str
    reason: str


@dataclass(frozen=True)
class WorkloadProjection:
    observations: tuple[dict[str, Any], ...]
    deployments: tuple[dict[str, Any], ...]
    checkpoints: tuple[dict[str, Any], ...]
    unknown_reasons: tuple[str, ...]


def match_workload_digest(
    *,
    defender_digest: object,
    observed_digest: object,
    defender_observed_at: object,
    workload_observed_at: object,
    observation_window_seconds: int = WORKLOAD_OBSERVATION_WINDOW_SECONDS,
) -> WorkloadDigestMatch:
    """Match only equal immutable digests observed inside the allowed window."""

    if observation_window_seconds <= 0:
        raise ValueError("observation_window_seconds must be positive")
    authoritative = normalize_digest(defender_digest)
    if not authoritative:
        return WorkloadDigestMatch(False, "", "malformed_defender_digest")
    observed = normalize_digest(observed_digest)
    if observed != authoritative:
        return WorkloadDigestMatch(False, authoritative, "no_exact_digest_observation")
    defender_time = _parse_time(defender_observed_at)
    workload_time = _parse_time(workload_observed_at)
    if defender_time is None or workload_time is None:
        return WorkloadDigestMatch(False, authoritative, "malformed_observation_time")
    if abs((workload_time - defender_time).total_seconds()) > observation_window_seconds:
        return WorkloadDigestMatch(False, authoritative, "stale_digest_observation")
    return WorkloadDigestMatch(True, authoritative, "")


def normalize_digest(value: object) -> str:
    text = str(value or "").strip().casefold()
    match = _DIGEST.search(text)
    return match.group(1).casefold() if match else ""


def workload_workspace_identity(connection_id: str, workspace_id: str) -> tuple[str, str]:
    """Normalize comparisons without changing persisted partition identities."""
    return connection_id.strip().casefold(), workspace_id.strip().casefold()


def _subscription_id(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    return text.casefold() if _SUBSCRIPTION_ID.fullmatch(text) else ""


def _cluster_subscription(value: object) -> str:
    if not isinstance(value, str):
        return ""
    parts = value.strip().split("/")
    if len(parts) < 4 or parts[0] or parts[1].casefold() != "subscriptions":
        return ""
    return _subscription_id(parts[2])


def _row_subscription(family: str, row: Mapping[str, Any]) -> str:
    declared = row.get("_SubscriptionId")
    subscription = _subscription_id(declared)
    if declared not in (None, "") and not subscription:
        return ""
    if family != "kube_pod_inventory":
        return subscription
    cluster = row.get("ClusterId")
    cluster_subscription = _cluster_subscription(cluster)
    if cluster not in (None, "") and not cluster_subscription:
        return ""
    if subscription and cluster_subscription and subscription != cluster_subscription:
        return ""
    return cluster_subscription or subscription


def _scoped_workload_rows(
    family: str,
    rows: Sequence[Mapping[str, Any]],
    allowed_subscriptions: set[str],
) -> tuple[tuple[Mapping[str, Any], ...], bool]:
    accepted: list[Mapping[str, Any]] = []
    incomplete = False
    for row in rows:
        subscription = _row_subscription(family, row)
        if not subscription:
            incomplete = True
        elif subscription in allowed_subscriptions:
            accepted.append(dict(row))
    return tuple(accepted), incomplete


def acquire_workload_inventory(
    *,
    logs_client: Any,
    connection_id: str,
    discovered_workspaces: Sequence[Mapping[str, Any]],
    subscriptions: Sequence[str] = (),
    discovery_complete: bool = True,
    tenant_id: str = "system",
    clock: Callable[[], datetime] | None = None,
) -> tuple[WorkloadAcquisitionOutcome, ...]:
    """Query every discovered workspace and family independently.

    KQL and workspace selection come from server-owned discovery, restricted to
    the subscription scope supplied by the connection-scoped runtime.
    """

    now = clock or (lambda: datetime.now(UTC))
    forbidden_authority_fields = {"query", "kql", "cluster", "scope", "workspace"}
    allowed_subscriptions = {value.strip().casefold() for value in subscriptions}
    workspaces: dict[str, tuple[str, str]] = {}
    conflicting_workspaces: set[str] = set()
    invalid_workspace = False
    for row in discovered_workspaces:
        if not isinstance(row, Mapping):
            invalid_workspace = True
            continue
        if forbidden_authority_fields.intersection(row):
            raise ValueError(
                "Container Insights accepts only server-discovered workspace records"
            )
        raw_workspace_id = row.get("workspaceId")
        if not isinstance(raw_workspace_id, str):
            invalid_workspace = True
            continue
        try:
            workspace_id = validate_workspace_id(raw_workspace_id)
        except ValueError:
            invalid_workspace = True
            continue
        raw_subscription_id = row.get("subscriptionId") or row.get("subscription_id")
        if not isinstance(raw_subscription_id, str) or not raw_subscription_id.strip():
            invalid_workspace = True
            continue
        subscription_id = raw_subscription_id.strip()
        if allowed_subscriptions and subscription_id.casefold() not in allowed_subscriptions:
            invalid_workspace = True
            continue
        key = workspace_id.casefold()
        existing = workspaces.get(key)
        if existing and existing[1].casefold() != subscription_id.casefold():
            invalid_workspace = True
            conflicting_workspaces.add(key)
            workspaces.pop(key)
        elif key not in conflicting_workspaces:
            workspaces.setdefault(key, (workspace_id, subscription_id))

    outcomes: list[WorkloadAcquisitionOutcome] = []
    if invalid_workspace or not discovery_complete or not workspaces:
        attempted_at = _iso(now())
        outcomes.append(
            WorkloadDiscoveryFailure(
                connection_id=connection_id,
                attempted_at=attempted_at,
                completed_at=_iso(now()),
                error_code=(
                    WorkloadFailureCode.MALFORMED_RESPONSE
                    if invalid_workspace
                    else WorkloadFailureCode.PROVIDER_UNAVAILABLE
                ),
                error_summary=(
                    "Log Analytics workspace discovery returned an invalid record."
                    if invalid_workspace
                    else "Log Analytics workspace discovery is unavailable or unconfirmed."
                ),
                tenant_id=tenant_id,
            )
        )
    methods = {
        "kube_pod_inventory": "query_kube_pod_inventory",
        "container_inventory": "query_container_inventory",
        "container_image_inventory": "query_container_image_inventory",
    }
    query_scope = allowed_subscriptions or {
        subscription.casefold() for _, subscription in workspaces.values()
    }
    for workspace_id, subscription_id in sorted(workspaces.values()):
        for family in WORKLOAD_QUERY_FAMILIES:
            attempted_at = _iso(now())
            try:
                if logs_client is None:
                    raise RuntimeError("Azure Monitor Logs client is unavailable")
                result = getattr(logs_client, methods[family])(workspace_id)
                if not isinstance(result, list) or not all(
                    isinstance(row, Mapping) for row in result
                ):
                    raise TypeError("Logs result must be a list of row mappings")
            except Exception as exc:  # noqa: BLE001 - converted to a safe typed outcome.
                code, summary = _safe_failure(exc)
                outcomes.append(
                    WorkloadQueryFailure(
                        connection_id=connection_id,
                        workspace_id=workspace_id,
                        subscription_id=subscription_id,
                        source_family=family,
                        source_table=WORKLOAD_QUERY_TABLES[family],
                        query_version=WORKLOAD_QUERY_VERSIONS[family],
                        attempted_at=attempted_at,
                        completed_at=_iso(now()),
                        error_code=code,
                        error_summary=summary,
                        tenant_id=tenant_id,
                    )
                )
            else:
                scoped_rows, scope_incomplete = _scoped_workload_rows(
                    family, result, query_scope
                )
                outcomes.append(
                    WorkloadQuerySuccess(
                        connection_id=connection_id,
                        workspace_id=workspace_id,
                        subscription_id=subscription_id,
                        source_family=family,
                        source_table=WORKLOAD_QUERY_TABLES[family],
                        query_version=WORKLOAD_QUERY_VERSIONS[family],
                        attempted_at=attempted_at,
                        completed_at=_iso(now()),
                        rows=scoped_rows,
                        allowed_subscriptions=tuple(sorted(query_scope)),
                        scope_incomplete=scope_incomplete,
                        tenant_id=tenant_id,
                    )
                )
    return tuple(outcomes)


def normalize_workload_evidence(
    *,
    connection_id: str,
    workspace_id: str,
    defender_rows: Sequence[Mapping[str, Any]],
    kube_pod_rows: Sequence[Mapping[str, Any]],
    container_rows: Sequence[Mapping[str, Any]],
    image_rows: Sequence[Mapping[str, Any]],
    attempted_generation: str,
    completed_at: str,
    observation_window_seconds: int = WORKLOAD_OBSERVATION_WINDOW_SECONDS,
) -> WorkloadProjection:
    """Normalize one successful workspace slice into durable product rows."""

    subscription_id = _first_text(
        *(row.get("subscriptionId") for row in defender_rows),
        *(row.get("_SubscriptionId") for row in kube_pod_rows),
    )
    tenant_id = _first_text(
        *(row.get("tenantId") or row.get("tenant_id") for row in defender_rows),
        "system",
    )
    outcomes = tuple(
        WorkloadQuerySuccess(
            connection_id=connection_id,
            workspace_id=workspace_id,
            subscription_id=subscription_id,
            source_family=family,
            source_table=WORKLOAD_QUERY_TABLES[family],
            query_version=WORKLOAD_QUERY_VERSIONS[family],
            attempted_at=completed_at,
            completed_at=completed_at,
            rows=tuple(dict(row) for row in rows),
            allowed_subscriptions=(subscription_id,) if subscription_id else (),
            tenant_id=tenant_id,
        )
        for family, rows in (
            ("kube_pod_inventory", kube_pod_rows),
            ("container_inventory", container_rows),
            ("container_image_inventory", image_rows),
        )
    )
    return activate_workload_partitions(
        outcomes=outcomes,
        defender_rows=defender_rows,
        attempted_generation=attempted_generation,
        completed_at=completed_at,
        observation_window_seconds=observation_window_seconds,
    )


def activate_workload_partitions(
    *,
    outcomes: Sequence[WorkloadAcquisitionOutcome],
    defender_rows: Sequence[Mapping[str, Any]],
    attempted_generation: str,
    completed_at: str,
    previous_observations: Sequence[Mapping[str, Any]] = (),
    previous_deployments: Sequence[Mapping[str, Any]] = (),
    previous_checkpoints: Sequence[Mapping[str, Any]] = (),
    observation_window_seconds: int = WORKLOAD_OBSERVATION_WINDOW_SECONDS,
) -> WorkloadProjection:
    """Select each connection/workspace/family partition independently.

    Successful partitions (including empty ones) replace only themselves.
    Failed or unresolved partitions carry their previous observations and
    effective generation. A failed workspace with no LKG emits no deployment.
    """

    prior_checkpoints = {
        _partition_key(row): dict(row)
        for row in previous_checkpoints
        if _partition_key(row)
    }
    prior_observations: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in previous_observations:
        prior_observations.setdefault(_partition_key(row), []).append(dict(row))
    prior_deployments: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in previous_deployments:
        prior_deployments.setdefault(
            (
                str(row.get("connection_id") or ""),
                str(row.get("workspace_id") or ""),
            ),
            [],
        ).append(dict(row))

    discovery_failures = [
        outcome for outcome in outcomes if isinstance(outcome, WorkloadDiscoveryFailure)
    ]
    query_outcomes = [
        outcome for outcome in outcomes if not isinstance(outcome, WorkloadDiscoveryFailure)
    ]
    previous_identities: dict[tuple[str, str], tuple[str, str]] = {}
    ambiguous_identities: set[tuple[str, str]] = set()
    previous_subscriptions: dict[tuple[str, str], set[str]] = {}
    for row in chain(previous_checkpoints, previous_observations, previous_deployments):
        identity = (
            str(row.get("connection_id") or ""),
            str(row.get("workspace_id") or ""),
        )
        if not all(value.strip() for value in identity):
            continue
        key = workload_workspace_identity(*identity)
        existing = previous_identities.setdefault(key, identity)
        if existing != identity:
            ambiguous_identities.add(key)
    for row in previous_checkpoints:
        key = workload_workspace_identity(
            str(row.get("connection_id") or ""),
            str(row.get("workspace_id") or ""),
        )
        subscription = str(row.get("subscription_id") or "").strip().casefold()
        if subscription and subscription != "not-applicable":
            previous_subscriptions.setdefault(key, set()).add(subscription)
    for row in previous_observations:
        key = workload_workspace_identity(
            str(row.get("connection_id") or ""),
            str(row.get("workspace_id") or ""),
        )
        provenance = _workload_provenance(row)
        subscription = _first_text(
            provenance.get("workspace_subscription_id"),
            row.get("subscription_id"),
        ).casefold()
        if subscription and subscription != "not-applicable":
            previous_subscriptions.setdefault(key, set()).add(subscription)
    queried_workspaces = {
        workload_workspace_identity(outcome.connection_id, outcome.workspace_id)
        for outcome in query_outcomes
    }
    for failure in discovery_failures:
        previous_workspaces: dict[tuple[str, str], str] = {}
        for row in chain(previous_checkpoints, previous_observations, previous_deployments):
            workspace = (
                str(row.get("connection_id") or ""),
                str(row.get("workspace_id") or ""),
            )
            normalized_workspace = workload_workspace_identity(*workspace)
            if (
                normalized_workspace[0] == failure.connection_id.strip().casefold()
                and normalized_workspace[1]
                and normalized_workspace not in queried_workspaces
            ):
                previous_workspaces.setdefault(
                    workspace, str(row.get("subscription_id") or "")
                )
        for workspace, subscription_id in sorted(previous_workspaces.items()):
            if prior_deployments.get(workspace) and any(
                not (
                    (prior_checkpoints.get((*workspace, family)) or {}).get(
                        "effective_generation"
                    )
                    or _first_text(
                        *(
                            row.get("effective_generation")
                            for row in prior_observations.get((*workspace, family), [])
                        )
                    )
                )
                for family in WORKLOAD_QUERY_FAMILIES
            ):
                raise ValueError(
                    "Cannot retain a workload deployment without its source partitions"
                )
            for family in WORKLOAD_QUERY_FAMILIES:
                query_outcomes.append(
                    WorkloadQueryFailure(
                        connection_id=workspace[0],
                        workspace_id=workspace[1],
                        subscription_id=subscription_id,
                        source_family=family,
                        source_table=WORKLOAD_QUERY_TABLES[family],
                        query_version=WORKLOAD_QUERY_VERSIONS[family],
                        attempted_at=failure.attempted_at,
                        completed_at=failure.completed_at,
                        error_code=failure.error_code,
                        error_summary=failure.error_summary,
                        tenant_id=failure.tenant_id,
                    )
                )
            queried_workspaces.add(workload_workspace_identity(*workspace))

    canonical_outcomes: list[WorkloadQueryOutcome] = []
    for outcome in query_outcomes:
        if isinstance(outcome, WorkloadQuerySuccess):
            allowed = {
                _subscription_id(value)
                for value in (outcome.allowed_subscriptions or (outcome.subscription_id,))
            }
            allowed.discard("")
            if not allowed:
                raise ValueError("Workload query subscription scope is unavailable")
            if _subscription_id(outcome.subscription_id) not in allowed:
                raise ValueError("Workload workspace subscription conflicts with query scope")
            scoped_rows, scope_incomplete = _scoped_workload_rows(
                outcome.source_family, outcome.rows, allowed
            )
            outcome = replace(
                outcome,
                rows=scoped_rows,
                scope_incomplete=outcome.scope_incomplete or scope_incomplete,
            )
        identity = (outcome.connection_id, outcome.workspace_id)
        key = workload_workspace_identity(*identity)
        previous_identity = previous_identities.get(key)
        if previous_identity is not None:
            subscriptions = previous_subscriptions.get(key, set())
            if (
                key in ambiguous_identities
                or len(subscriptions) > 1
                or (
                    subscriptions
                    and outcome.subscription_id.strip().casefold() not in subscriptions
                )
            ):
                raise ValueError("Previous workload workspace has a conflicting identity or subscription")
            if previous_identity != identity:
                outcome = replace(
                    outcome,
                    connection_id=previous_identity[0],
                    workspace_id=previous_identity[1],
                )
        canonical_outcomes.append(outcome)
    query_outcomes = canonical_outcomes

    observations: list[dict[str, Any]] = []
    current_observations: list[dict[str, Any]] = []
    checkpoints: list[dict[str, Any]] = []
    outcomes_by_workspace: dict[tuple[str, str], list[WorkloadQueryOutcome]] = {}
    carried_workspaces: set[tuple[str, str]] = set()
    partial_workspaces: set[tuple[str, str]] = set()
    unavailable_workspaces: set[tuple[str, str]] = set()

    for outcome in query_outcomes:
        partition = (
            outcome.connection_id,
            outcome.workspace_id,
            outcome.source_family,
        )
        outcomes_by_workspace.setdefault(partition[:2], []).append(outcome)
        checkpoint_key = workload_checkpoint_key(*partition)
        prior_checkpoint = prior_checkpoints.get(partition)
        if isinstance(outcome, WorkloadQuerySuccess):
            effective_generation = attempted_generation
            fresh_rows = [
                _observation_row(
                    outcome,
                    row,
                    attempted_generation=attempted_generation,
                    effective_generation=effective_generation,
                    completed_at=completed_at,
                )
                for row in outcome.rows
            ]
            current_observations.extend(fresh_rows)
            if outcome.scope_incomplete:
                partial_workspaces.add(partition[:2])
                old_rows = prior_observations.get(partition, [])
                old_generation = str(
                    (prior_checkpoint or {}).get("effective_generation")
                    or _first_text(*(row.get("effective_generation") for row in old_rows))
                )
                carried_forward = bool(old_generation and (old_rows or prior_checkpoint))
                by_id = {str(row["observation_id"]): dict(row) for row in old_rows}
                for row in fresh_rows:
                    by_id.setdefault(str(row["observation_id"]), row)
                partition_rows = list(by_id.values())
                state = "partial"
                last_success_at = str((prior_checkpoint or {}).get("last_success_at") or "")
                safe_error_code = "unverified_scope"
                safe_error_summary = "Some Container Insights rows lack a verified subscription."
                lkg_generation = old_generation if carried_forward else ""
            else:
                partition_rows = fresh_rows
                state = "healthy-empty" if outcome.healthy_empty else "complete"
                last_success_at = outcome.completed_at
                safe_error_code = ""
                safe_error_summary = ""
                carried_forward = False
                lkg_generation = ""
        else:
            old_rows = prior_observations.get(partition, [])
            effective_generation = str(
                (prior_checkpoint or {}).get("effective_generation")
                or _first_text(
                    *(row.get("effective_generation") for row in old_rows)
                )
            )
            carried_forward = bool(
                effective_generation and (old_rows or prior_checkpoint)
            )
            if carried_forward:
                carried_workspaces.add(partition[:2])
                partition_rows = [dict(row) for row in old_rows]
                lkg_generation = effective_generation
                state = "stale"
                last_success_at = str(
                    (prior_checkpoint or {}).get("last_success_at") or ""
                )
            else:
                unavailable_workspaces.add(partition[:2])
                partition_rows = []
                effective_generation = ""
                lkg_generation = ""
                state = "unavailable"
                last_success_at = ""
            safe_error_code = outcome.error_code.value
            safe_error_summary = outcome.error_summary
        observations.extend(partition_rows)
        checkpoints.append(
            _checkpoint_row(
                outcome,
                checkpoint_key=checkpoint_key,
                attempted_generation=attempted_generation,
                effective_generation=effective_generation,
                completed_at=completed_at,
                state=state,
                row_count=len(partition_rows),
                last_success_at=last_success_at,
                carried_forward=carried_forward,
                lkg_generation=lkg_generation,
                safe_error_code=safe_error_code,
                safe_error_summary=safe_error_summary,
                unknown_reason_counts={},
            )
        )

    observation_ids = {row["observation_id"] for row in observations}
    for partition, old_rows in prior_observations.items():
        if partition[:2] not in (carried_workspaces | partial_workspaces):
            continue
        for row in old_rows:
            observation_id = row["observation_id"]
            if observation_id not in observation_ids:
                observations.append(dict(row))
                observation_ids.add(observation_id)

    deployments: list[dict[str, Any]] = []
    unknown_reasons: list[str] = (
        ["workspace_discovery_unavailable"] if discovery_failures else []
    )
    for workspace, workspace_outcomes in sorted(outcomes_by_workspace.items()):
        if workspace in partial_workspaces:
            unknown_reasons.extend(
                "unverified_workload_scope" for _ in defender_rows or (None,)
            )
        families = {outcome.source_family for outcome in workspace_outcomes}
        if families != set(WORKLOAD_QUERY_FAMILIES) or workspace in unavailable_workspaces:
            unknown_reasons.extend("source_unavailable" for _ in defender_rows)
            continue
        if workspace in carried_workspaces or workspace in partial_workspaces:
            if prior_deployments.get(workspace):
                if workspace in carried_workspaces:
                    unknown_reasons.extend(
                        "stale_workload_evidence" for _ in defender_rows or (None,)
                    )
                for previous in prior_deployments[workspace]:
                    retained = dict(previous)
                    effective_generation = str(
                        retained.get("effective_generation")
                        or retained.get("lkg_source_generation")
                        or ""
                    )
                    retained.update(
                        {
                            "attempted_generation": attempted_generation,
                            "effective_generation": effective_generation,
                            "lkg_source_generation": effective_generation,
                            "carried_forward": True,
                        }
                    )
                    retained["change_version"] = _content_hash(
                        {
                            key: value
                            for key, value in retained.items()
                            if key != "change_version"
                        }
                    )
                    deployments.append(retained)
            elif workspace in carried_workspaces:
                unknown_reasons.extend(
                    "stale_without_deployment_lkg" for _ in defender_rows
                )
            if workspace in carried_workspaces:
                continue
        workspace_observations = [
            row
            for row in current_observations
            if (
                str(row.get("connection_id") or ""),
                str(row.get("workspace_id") or ""),
            )
            == workspace
        ]
        projected, reasons = _match_deployments(
            defender_rows,
            workspace_observations,
            attempted_generation=attempted_generation,
            completed_at=completed_at,
            observation_window_seconds=observation_window_seconds,
        )
        projected_ids = {row["deployment_id"] for row in projected}
        deployments = [
            row for row in deployments
            if row["deployment_id"] not in projected_ids
        ]
        deployments.extend(projected)
        unknown_reasons.extend(reasons)

    reason_counts = dict(sorted(Counter(unknown_reasons).items()))
    if reason_counts:
        for row in checkpoints:
            row["unknown_reason_counts_json"] = _canonical_json(reason_counts)
            row["change_version"] = _content_hash(
                {key: value for key, value in row.items() if key != "change_version"}
            )

    return WorkloadProjection(
        observations=tuple(sorted(observations, key=lambda row: row["observation_id"])),
        deployments=tuple(sorted(deployments, key=lambda row: row["deployment_id"])),
        checkpoints=tuple(sorted(checkpoints, key=lambda row: row["checkpoint_key"])),
        unknown_reasons=tuple(sorted(unknown_reasons)),
    )


def workload_checkpoint_key(
    connection_id: str,
    workspace_id: str,
    source_family: str,
) -> str:
    identity = _canonical_json(
        [
            WORKLOAD_CHECKPOINT_KEY_VERSION,
            connection_id,
            workspace_id,
            source_family,
        ]
    )
    return f"workload-checkpoint:v{WORKLOAD_CHECKPOINT_KEY_VERSION}:{hashlib.sha256(identity.encode()).hexdigest()}"


def workload_coverage_unknown_counts(
    checkpoints: Iterable[Mapping[str, Any]],
) -> dict[str, int]:
    """Validate and aggregate uncertainty repeated across workload query families."""
    counts: Counter[str] = Counter()
    for checkpoint in checkpoints:
        value = checkpoint.get("unknown_reason_counts_json")
        try:
            parsed = json.loads(str(value or "{}"))
        except json.JSONDecodeError as exc:
            raise ValueError("Workload coverage reason counts are malformed") from exc
        if not isinstance(parsed, Mapping):
            raise TypeError("Workload coverage reason counts must be a mapping")
        for reason, count in parsed.items():
            if (
                not isinstance(reason, str)
                or not reason.strip()
                or isinstance(count, bool)
                or not isinstance(count, int)
                or count < 0
            ):
                raise ValueError("Workload coverage reason counts are invalid")
            if count:
                counts[reason] = max(counts[reason], count)
    return dict(counts)


def workload_generation_matches(
    deployment: Mapping[str, Any],
    checkpoint: Mapping[str, Any],
    checkpoints: Iterable[Mapping[str, Any]],
) -> bool:
    """Validate fresh or carried deployment generations against source status."""
    effective = str(deployment.get("effective_generation") or "")
    attempted = str(deployment.get("attempted_generation") or "")
    carried = deployment.get("carried_forward")
    if not effective or not attempted or not isinstance(carried, bool):
        return False
    if (
        str(checkpoint.get("attempted_generation") or "") != attempted
        or str(deployment.get("connection_id") or "")
        != str(checkpoint.get("connection_id") or "")
        or str(deployment.get("workspace_id") or "")
        != str(checkpoint.get("workspace_id") or "")
        or str(deployment.get("tenant_id") or "").strip().casefold()
        != str(checkpoint.get("tenant_id") or "").strip().casefold()
        or str(deployment.get("subscription_id") or "").strip().casefold()
        != str(checkpoint.get("subscription_id") or "").strip().casefold()
    ):
        return False
    if not carried:
        return effective == str(checkpoint.get("effective_generation") or "")
    if str(deployment.get("lkg_source_generation") or "") != effective:
        return False
    return any(
        str(row.get("connection_id") or "") == str(checkpoint.get("connection_id") or "")
        and str(row.get("workspace_id") or "") == str(checkpoint.get("workspace_id") or "")
        and str(row.get("tenant_id") or "").strip().casefold()
        == str(checkpoint.get("tenant_id") or "").strip().casefold()
        and str(row.get("subscription_id") or "").strip().casefold()
        == str(checkpoint.get("subscription_id") or "").strip().casefold()
        and str(row.get("attempted_generation") or "") == attempted
        and str(row.get("completeness") or row.get("status") or "").casefold()
        in {"partial", "stale"}
        and str(row.get("status") or row.get("completeness") or "").casefold()
        == str(row.get("completeness") or row.get("status") or "").casefold()
        for row in checkpoints
    )


def _observation_row(
    outcome: WorkloadQuerySuccess,
    source_row: Mapping[str, Any],
    *,
    attempted_generation: str,
    effective_generation: str,
    completed_at: str,
) -> dict[str, Any]:
    resource_subscription = _row_subscription(outcome.source_family, source_row)
    if not resource_subscription:
        raise ValueError("Workload observation has an unverified subscription")
    observed_at = _first_text(
        source_row.get("TimeGenerated"),
        source_row.get("timeGenerated"),
    )
    container_id = _first_text(
        source_row.get("ContainerID"),
        source_row.get("ContainerId"),
        source_row.get("container_id"),
    )
    digest = normalize_digest(
        _first_text(
            source_row.get("ImageID"),
            source_row.get("ImageId"),
            source_row.get("Image"),
            source_row.get("image_id"),
        )
    )
    checkpoint_key = workload_checkpoint_key(
        outcome.connection_id,
        outcome.workspace_id,
        outcome.source_family,
    )
    payload_hash = _content_hash(dict(source_row))
    observation_id = (
        f"workload-observation:v1:"
        f"{hashlib.sha256(_canonical_json([checkpoint_key, observed_at, payload_hash]).encode()).hexdigest()}"
    )
    content = {
        "observation_id": observation_id,
        "checkpoint_key": checkpoint_key,
        "checkpoint_key_version": WORKLOAD_CHECKPOINT_KEY_VERSION,
        "contract_version": WORKLOAD_CONTRACT_VERSION,
        "connection_id": outcome.connection_id,
        "workspace_id": outcome.workspace_id,
        "source_family": outcome.source_family,
        "source_table": outcome.source_table,
        "query_version": outcome.query_version,
        "attempted_generation": attempted_generation,
        "effective_generation": effective_generation,
        "observed_at": observed_at,
        "cluster_id": _first_text(source_row.get("ClusterId"), source_row.get("cluster_id")),
        "namespace": _first_text(source_row.get("Namespace"), source_row.get("namespace")),
        "controller_kind": _first_text(
            source_row.get("ControllerKind"), source_row.get("controller_kind")
        ),
        "controller_name": _first_text(
            source_row.get("ControllerName"), source_row.get("controller_name")
        ),
        "pod_name": _first_text(source_row.get("Name"), source_row.get("PodName")),
        "pod_uid": _first_text(source_row.get("PodUid"), source_row.get("PodUID")),
        "container_id": container_id,
        "container_name": _first_text(
            source_row.get("ContainerName"), source_row.get("Name")
        ),
        "image_digest": digest,
        "repository": _first_text(
            source_row.get("Repository"), source_row.get("Image")
        ),
        "tag": _first_text(source_row.get("Tag"), source_row.get("ImageTag")),
        "provider_row_hash": payload_hash,
        "lkg_source_generation": "",
        "carried_forward": False,
        "provenance_json": _canonical_json(
            {
                "connection_id": outcome.connection_id,
                "workspace_id": outcome.workspace_id,
                "workspace_subscription_id": outcome.subscription_id,
                "resource_subscription_id": resource_subscription,
                "source_table": outcome.source_table,
                "query_version": outcome.query_version,
            }
        ),
    }
    return _with_base(
        content,
        tenant_id=outcome.tenant_id or "system",
        subscription_id=resource_subscription,
        resource_id=observation_id,
        timestamp=observed_at or completed_at,
        ingestion_run_id=attempted_generation,
    )


def _match_deployments(
    defender_rows: Sequence[Mapping[str, Any]],
    observations: Sequence[Mapping[str, Any]],
    *,
    attempted_generation: str,
    completed_at: str,
    observation_window_seconds: int,
) -> tuple[list[dict[str, Any]], list[str]]:
    pods = [
        row for row in observations if row.get("source_family") == "kube_pod_inventory"
    ]
    containers = [
        row for row in observations if row.get("source_family") == "container_inventory"
    ]
    images = [
        row
        for row in observations
        if row.get("source_family") == "container_image_inventory"
    ]
    deployments: list[dict[str, Any]] = []
    unknowns: list[str] = []
    # ARG can return one image assessment per vulnerable package and the
    # subassessment lane can describe the same digest.  Sort the provider
    # evidence before projection so duplicate deployment identities select a
    # stable representative rather than depending on response order.
    ordered_defender_rows = sorted(
        defender_rows,
        key=lambda row: (
            _defender_digest(row),
            _defender_observed_at(row),
            _first_text(row.get("id"), row.get("sourceId")),
        ),
    )

    def in_defender_scope(
        row: Mapping[str, Any], subscription: str, tenant: str
    ) -> bool:
        row_tenant = str(row.get("tenant_id") or "").strip().casefold()
        return (
            _subscription_id(row.get("subscription_id")) == subscription
            and row_tenant in {"system", tenant}
        )

    seen_deployment_ids: set[str] = set()
    for defender in ordered_defender_rows:
        digest = _defender_digest(defender)
        defender_time = _defender_observed_at(defender)
        defender_subscription = _subscription_id(
            defender.get("subscriptionId") or defender.get("subscription_id")
        )
        defender_tenant = _first_text(
            defender.get("tenantId"), defender.get("tenant_id")
        ).casefold()
        if not defender_subscription or not defender_tenant:
            unknowns.append("unverified_defender_scope")
            continue
        if not digest:
            unknowns.append("malformed_defender_digest")
            continue
        if not defender_time:
            unknowns.append("missing_defender_provider_event_time")
            continue
        if _parse_time(defender_time) is None:
            unknowns.append("malformed_defender_provider_event_time")
            continue

        exact_images = [
            row for row in images
            if row.get("image_digest") == digest
            and in_defender_scope(row, defender_subscription, defender_tenant)
        ]
        exact_containers = [
            row for row in containers
            if row.get("image_digest") == digest
            and in_defender_scope(row, defender_subscription, defender_tenant)
        ]
        if not exact_images or not exact_containers:
            unknowns.append("no_exact_digest_observation")
            continue

        matching_pairs: list[tuple[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]]] = []
        stale_seen = False
        conflict_seen = False
        workload_time_qualities = {
            _provider_time_quality(row.get("observed_at"))
            for row in (*exact_images, *exact_containers)
        }
        for container in exact_containers:
            container_id = str(container.get("container_id") or "")
            related_pods = [
                pod for pod in pods
                if container_id
                and str(pod.get("container_id") or "") == container_id
                and in_defender_scope(pod, defender_subscription, defender_tenant)
                and _cluster_subscription(pod.get("cluster_id")) == defender_subscription
            ]
            workload_time_qualities.update(
                _provider_time_quality(pod.get("observed_at"))
                for pod in related_pods
            )
            if len(
                {
                    (
                        str(pod.get("cluster_id") or ""),
                        str(pod.get("namespace") or ""),
                        str(pod.get("controller_kind") or ""),
                        str(pod.get("controller_name") or ""),
                        str(pod.get("pod_uid") or ""),
                    )
                    for pod in related_pods
                }
            ) > 1:
                conflict_seen = True
                continue
            for pod in related_pods:
                container_match = match_workload_digest(
                    defender_digest=digest,
                    observed_digest=digest,
                    defender_observed_at=defender_time,
                    workload_observed_at=container.get("observed_at"),
                    observation_window_seconds=observation_window_seconds,
                )
                pod_match = match_workload_digest(
                    defender_digest=digest,
                    observed_digest=digest,
                    defender_observed_at=defender_time,
                    workload_observed_at=pod.get("observed_at"),
                    observation_window_seconds=observation_window_seconds,
                )
                image_matches = [
                    (
                        image,
                        match_workload_digest(
                            defender_digest=digest,
                            observed_digest=digest,
                            defender_observed_at=defender_time,
                            workload_observed_at=image.get("observed_at"),
                            observation_window_seconds=observation_window_seconds,
                        ),
                    )
                    for image in exact_images
                ]
                valid_images = [
                    image for image, matched in image_matches if matched.matched
                ]
                if container_match.matched and pod_match.matched and valid_images:
                    image = min(
                        valid_images,
                        key=lambda row: (
                            _time_distance_seconds(
                                defender_time,
                                row.get("observed_at"),
                            ),
                            str(row.get("observation_id") or ""),
                        ),
                    )
                    matching_pairs.append((pod, container, image))
                else:
                    stale_seen = stale_seen or any(
                        item.reason == "stale_digest_observation"
                        for item in (
                            container_match,
                            pod_match,
                            *(matched for _, matched in image_matches),
                        )
                    )
        if conflict_seen:
            unknowns.append("conflicting_runtime_evidence")
            continue
        if not matching_pairs:
            if "missing" in workload_time_qualities:
                unknowns.append("missing_workload_provider_event_time")
            elif "malformed" in workload_time_qualities:
                unknowns.append("malformed_workload_provider_event_time")
            elif stale_seen:
                unknowns.append("stale_digest_observation")
            else:
                unknowns.append("no_workload_observation")
            continue

        for pod, container, image in matching_pairs:
            identity_parts = [
                WORKLOAD_CONTRACT_VERSION,
                str(pod.get("connection_id") or ""),
                str(pod.get("workspace_id") or ""),
                digest,
                str(pod.get("cluster_id") or ""),
                str(pod.get("namespace") or ""),
                str(pod.get("controller_kind") or ""),
                str(pod.get("controller_name") or ""),
                str(pod.get("pod_uid") or ""),
                str(container.get("container_id") or ""),
            ]
            deployment_id = (
                "workload-deployment:v1:"
                f"{digest}:"
                f"{hashlib.sha256(_canonical_json(identity_parts).encode()).hexdigest()}"
            )
            if deployment_id in seen_deployment_ids:
                continue
            seen_deployment_ids.add(deployment_id)
            defender_id = _first_text(defender.get("id"), defender.get("sourceId"))
            effective_generation = str(pod.get("effective_generation") or attempted_generation)
            content = {
                "deployment_id": deployment_id,
                "checkpoint_key": str(pod.get("checkpoint_key") or ""),
                "checkpoint_key_version": WORKLOAD_CHECKPOINT_KEY_VERSION,
                "contract_version": WORKLOAD_CONTRACT_VERSION,
                "connection_id": str(pod.get("connection_id") or ""),
                "workspace_id": str(pod.get("workspace_id") or ""),
                "defender_observation_id": defender_id,
                "image_digest": digest,
                "cluster_id": str(pod.get("cluster_id") or ""),
                "namespace": str(pod.get("namespace") or ""),
                "controller_kind": str(pod.get("controller_kind") or ""),
                "controller_name": str(pod.get("controller_name") or ""),
                "pod_name": str(pod.get("pod_name") or ""),
                "pod_uid": str(pod.get("pod_uid") or ""),
                "container_id": str(container.get("container_id") or ""),
                "container_name": str(container.get("container_name") or ""),
                "observed_at": max(
                    str(pod.get("observed_at") or ""),
                    str(container.get("observed_at") or ""),
                    str(image.get("observed_at") or ""),
                ),
                "defender_observed_at": defender_time,
                "repository": str(image.get("repository") or container.get("repository") or ""),
                "tag": str(image.get("tag") or ""),
                "attempted_generation": attempted_generation,
                "effective_generation": effective_generation,
                "lkg_source_generation": "",
                "carried_forward": False,
                "unknown_reason": "",
                "provenance_json": _canonical_json(
                    {
                        "defender_observation_id": defender_id,
                        "pod_observation_id": pod.get("observation_id"),
                        "container_observation_id": container.get("observation_id"),
                        "image_observation_id": image.get("observation_id"),
                    }
                ),
            }
            deployments.append(
                _with_base(
                    content,
                    tenant_id=_first_text(
                        defender.get("tenantId"), defender.get("tenant_id"), "system"
                    ),
                    subscription_id=_first_text(
                        pod.get("subscription_id"),
                        "not-applicable",
                    ),
                    resource_id=deployment_id,
                    timestamp=content["observed_at"] or completed_at,
                    ingestion_run_id=attempted_generation,
                )
            )
    return deployments, unknowns


def _checkpoint_row(
    outcome: WorkloadQueryOutcome,
    *,
    checkpoint_key: str,
    attempted_generation: str,
    effective_generation: str,
    completed_at: str,
    state: str,
    row_count: int,
    last_success_at: str,
    carried_forward: bool,
    lkg_generation: str,
    safe_error_code: str,
    safe_error_summary: str,
    unknown_reason_counts: Mapping[str, int],
) -> dict[str, Any]:
    content = {
        "checkpoint_key": checkpoint_key,
        "checkpoint_key_version": WORKLOAD_CHECKPOINT_KEY_VERSION,
        "contract_version": WORKLOAD_CONTRACT_VERSION,
        "connection_id": outcome.connection_id,
        "workspace_id": outcome.workspace_id,
        "source_family": outcome.source_family,
        "source_table": outcome.source_table,
        "query_version": outcome.query_version,
        "status": state,
        "attempted_generation": attempted_generation,
        "effective_generation": effective_generation,
        "attempted_at": outcome.attempted_at,
        "completed_at": outcome.completed_at or completed_at,
        "last_success_at": last_success_at,
        "row_count": row_count,
        "carried_forward": carried_forward,
        "lkg_source_generation": lkg_generation,
        "completeness": state,
        "safe_error_code": safe_error_code,
        "safe_error_summary": safe_error_summary,
        "unknown_reason_counts_json": _canonical_json(dict(unknown_reason_counts)),
    }
    return _with_base(
        content,
        tenant_id=outcome.tenant_id or "system",
        subscription_id=outcome.subscription_id or "not-applicable",
        resource_id=checkpoint_key,
        timestamp=outcome.completed_at or completed_at,
        ingestion_run_id=attempted_generation,
    )


def _with_base(
    content: Mapping[str, Any],
    *,
    tenant_id: str,
    subscription_id: str,
    resource_id: str,
    timestamp: str,
    ingestion_run_id: str,
) -> dict[str, Any]:
    return {
        "tenant_id": tenant_id or "system",
        "subscription_id": subscription_id or "not-applicable",
        "resource_id": resource_id,
        "timestamp": timestamp,
        "change_version": _content_hash(content),
        "ingestion_run_id": ingestion_run_id,
        **content,
    }


def _partition_key(row: Mapping[str, Any]) -> tuple[str, str, str]:
    values = (
        str(row.get("connection_id") or ""),
        str(row.get("workspace_id") or ""),
        str(row.get("source_family") or ""),
    )
    return values if all(values) else ("", "", "")


def _workload_provenance(row: Mapping[str, Any]) -> Mapping[str, Any]:
    value = row.get("provenance_json")
    if value in (None, ""):
        return {}
    if isinstance(value, Mapping):
        return value
    if not isinstance(value, str):
        raise TypeError("Workload provenance is invalid")
    try:
        parsed = json.loads(value)
    except ValueError as exc:
        raise ValueError("Workload provenance is invalid") from exc
    if not isinstance(parsed, Mapping):
        raise TypeError("Workload provenance is invalid")
    return parsed


def _defender_digest(row: Mapping[str, Any]) -> str:
    properties = _mapping(row.get("properties"))
    additional = _mapping(properties.get("additionalData"))
    resource_additional = _resource_additional_data(properties)
    return normalize_digest(
        _first_text(
            row.get("imageDigest"),
            row.get("image_digest"),
            additional.get("imageDigest"),
            additional.get("ImageDigest"),
            resource_additional.get("Digest"),
            resource_additional.get("digest"),
        )
    )


def _defender_observed_at(row: Mapping[str, Any]) -> str:
    properties = _mapping(row.get("properties"))
    status = _mapping(properties.get("status"))
    return _first_text(
        row.get("providerEventTime"),
        row.get("provider_event_time"),
        properties.get("timeGenerated"),
        properties.get("statusChangeDate"),
        status.get("statusChangeDate"),
    )


def _resource_additional_data(
    properties: Mapping[str, Any],
) -> Mapping[str, Any]:
    raw = (
        properties.get("resourceAdditionalData")
        if properties.get("resourceAdditionalData") is not None
        else properties.get("ResourceAdditionalData")
    )
    if isinstance(raw, Mapping):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, Mapping) else {}


def _provider_time_quality(value: object) -> str:
    if not str(value or "").strip():
        return "missing"
    return "provider" if _parse_time(value) is not None else "malformed"


def _safe_failure(exc: BaseException) -> tuple[WorkloadFailureCode, str]:
    text = str(exc).casefold()
    if isinstance(exc, TimeoutError) or "timed out" in text or "timeout" in text:
        return WorkloadFailureCode.PROVIDER_TIMEOUT, "Container Insights query timed out."
    if "401" in text or "403" in text or "unauthorized" in text or "forbidden" in text:
        return (
            WorkloadFailureCode.AUTHORIZATION_FAILED,
            "Container Insights authorization failed.",
        )
    if isinstance(exc, (TypeError, ValueError)) or "valid json" in text:
        return (
            WorkloadFailureCode.MALFORMED_RESPONSE,
            "Container Insights returned an invalid response.",
        )
    return WorkloadFailureCode.PROVIDER_UNAVAILABLE, "Container Insights query failed."


def _parse_time(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _time_distance_seconds(left: object, right: object) -> float:
    left_time = _parse_time(left)
    right_time = _parse_time(right)
    if left_time is None or right_time is None:
        return float("inf")
    return abs((right_time - left_time).total_seconds())


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _first_text(*values: object) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _content_hash(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode()).hexdigest()


__all__ = [
    "WORKLOAD_CHECKPOINT_KEY_VERSION",
    "WORKLOAD_CONTRACT_VERSION",
    "WORKLOAD_OBSERVATION_WINDOW_SECONDS",
    "WORKLOAD_QUERY_FAMILIES",
    "WorkloadAcquisitionOutcome",
    "WorkloadDigestMatch",
    "WorkloadDiscoveryFailure",
    "WorkloadFailureCode",
    "WorkloadProjection",
    "WorkloadQueryFailure",
    "WorkloadQueryOutcome",
    "WorkloadQuerySuccess",
    "acquire_workload_inventory",
    "activate_workload_partitions",
    "match_workload_digest",
    "normalize_digest",
    "normalize_workload_evidence",
    "workload_checkpoint_key",
    "workload_generation_matches",
    "workload_workspace_identity",
]
