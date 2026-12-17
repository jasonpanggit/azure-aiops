"""Adapters binding canonical Exposure normalization to temporal products."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import pyarrow as pa

from fabric.schema_registry import schema_for
from intelligence.vulnerability.connector import (
    canonical_enrichment_identifier,
    canonical_enrichment_source,
    enrichment_provenance_hash,
    sanitize_enrichment_payload,
)
from intelligence.vulnerability.workload_inventory import (
    workload_coverage_unknown_counts,
)

from .exposure_provenance import ExposureProvenanceIndex
from .normalization import NormalizedExposure
from .observations import ExposureObservation, current_key_for, evidence_family
from .projector import ExposureCurrent, project_all

GOLD_EXPOSURE_FACTS_TABLE = "gold_exposure_facts"
GOLD_EXPOSURE_DIMENSIONS_TABLE = "gold_exposure_dimensions"
GOLD_EXPOSURE_FACETS_TABLE = "gold_exposure_facets"
GOLD_EXPOSURE_SUMMARIES_TABLE = "gold_exposure_summaries"
GOLD_EXPOSURE_EVIDENCE_TABLE = "gold_exposure_evidence"
EXPOSURE_GOLD_TABLES = (
    GOLD_EXPOSURE_FACTS_TABLE,
    GOLD_EXPOSURE_DIMENSIONS_TABLE,
    GOLD_EXPOSURE_FACETS_TABLE,
    GOLD_EXPOSURE_SUMMARIES_TABLE,
    GOLD_EXPOSURE_EVIDENCE_TABLE,
)
GOLD_EXPOSURE_CONTRACT_VERSION = "1.0.0"

_FACET_DIMENSIONS = (
    "target_kind",
    "source_family",
    "source_state",
    "current_state",
    "severity",
    "completeness",
    "subscription_id",
    "connection_id",
    "deployment_state",
)
_SEVERITY_RANK = {
    "critical": 5,
    "high": 4,
    "medium": 3,
    "moderate": 3,
    "low": 2,
    "informational": 1,
    "unknown": 0,
}
_SAFE_ENRICHMENT_ERROR_CODES = frozenset(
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


@dataclass(frozen=True)
class AumLegacyRetirementCoverage:
    """Unambiguous subscription-wide or explicitly mapped AUM migration coverage."""

    fully_authoritative_subscriptions: frozenset[tuple[str, str]] = frozenset()
    mapped_legacy_scopes: frozenset[tuple[str, str, str]] = frozenset()

    def retires(
        self,
        *,
        tenant_id: str,
        subscription_id: str,
        connection_id: str,
    ) -> bool:
        """Return whether this legacy connection is owned by authoritative snapshots."""

        tenant = tenant_id.strip().casefold()
        subscription = subscription_id.strip().casefold()
        connection = connection_id.strip().casefold()
        return connection.startswith("legacy:") and (
            (tenant, subscription) in self.fully_authoritative_subscriptions
            or (tenant, subscription, connection) in self.mapped_legacy_scopes
        )


@dataclass(frozen=True)
class ExposureTemporalProjection:
    observations: tuple[ExposureObservation, ...]
    current: tuple[ExposureCurrent, ...]
    generation_id: str
    aum_snapshot_scopes: frozenset[tuple[str, str, str]] = frozenset()
    authoritative_aum_scopes: frozenset[tuple[str, str, str]] = frozenset()
    authoritative_aum_current_keys: frozenset[
        tuple[str, str, str, str]
    ] = frozenset()
    aum_legacy_retirement_coverage: AumLegacyRetirementCoverage = (
        AumLegacyRetirementCoverage()
    )
    # Source-inactive container-image findings carried unchanged for the stage
    # that restricts them to open keys; they are not observations.
    image_resolutions: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class ContainerExposureProjection:
    """Type-safe digest findings plus honest workload coverage metadata."""

    findings: tuple[dict[str, Any], ...]
    coverage: dict[str, Any]


@dataclass(frozen=True)
class ExposureGoldProjection:
    """One deterministic, generation-pinned Exposure serving model."""

    facts: tuple[dict[str, Any], ...]
    dimensions: tuple[dict[str, Any], ...]
    facets: tuple[dict[str, Any], ...]
    summaries: tuple[dict[str, Any], ...]
    evidence: tuple[dict[str, Any], ...]
    generation_id: str
    projected_at: str
    reconciliation: dict[str, Any]

    def as_tables(self) -> dict[str, list[dict[str, Any]]]:
        return {
            GOLD_EXPOSURE_FACTS_TABLE: [dict(row) for row in self.facts],
            GOLD_EXPOSURE_DIMENSIONS_TABLE: [
                dict(row) for row in self.dimensions
            ],
            GOLD_EXPOSURE_FACETS_TABLE: [dict(row) for row in self.facets],
            GOLD_EXPOSURE_SUMMARIES_TABLE: [
                dict(row) for row in self.summaries
            ],
            GOLD_EXPOSURE_EVIDENCE_TABLE: [
                dict(row) for row in self.evidence
            ],
        }


_SEVERITY_SCORE = {
    "critical": 100.0,
    "high": 75.0,
    "medium": 50.0,
    "moderate": 50.0,
    "low": 25.0,
    "informational": 0.0,
    "unknown": 0.0,
}


def project_granular_container_exposure(
    datasets: Mapping[str, Iterable[Mapping[str, Any]]],
) -> ContainerExposureProjection:
    """Project granular container facts without server or alias inference."""

    digests = {
        str(row.get("image_digest_id") or ""): dict(row)
        for row in datasets.get("silver_container_image_digests", ())
    }
    observations = [
        dict(row)
        for row in datasets.get(
            "silver_container_vulnerability_observations",
            (),
        )
    ]
    deployments = [
        dict(row)
        for row in datasets.get("silver_workload_deployments", ())
    ]
    checkpoints = [
        dict(row)
        for row in datasets.get("metadata_workload_source_checkpoints", ())
    ]
    _validate_container_projection_inputs(
        digests,
        observations,
        deployments,
    )

    evidence_deployments = [
        row
        for row in deployments
        if not str(row.get("unknown_reason") or "")
        and str(row.get("image_digest") or "")
        and str(row.get("effective_generation") or "")
    ]
    by_digest: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    retained_by_digest: dict[tuple[str, str, str], set[str]] = {}
    for deployment in evidence_deployments:
        key = _scoped_container_digest(deployment)
        if deployment.get("carried_forward") is True:
            retained_by_digest.setdefault(key, set()).add(
                str(deployment.get("deployment_id") or "")
            )
        else:
            by_digest.setdefault(key, []).append(deployment)
    unknown_reason_counts: Counter[str] = Counter()
    unknown_generation_values: set[str] = set()
    if observations and not checkpoints:
        unknown_reason_counts["source_unavailable"] = 1
    for checkpoint in checkpoints:
        attempted_generation = str(
            checkpoint.get("attempted_generation") or ""
        )
        reason_counts = workload_coverage_unknown_counts((checkpoint,))
        for reason, count in reason_counts.items():
            unknown_reason_counts[reason] = max(
                unknown_reason_counts[reason], count
            )
            if attempted_generation:
                unknown_generation_values.add(attempted_generation)

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for observation in observations:
        key = (
            str(observation.get("image_digest_id") or ""),
            str(observation.get("cve_id") or "").upper(),
        )
        grouped.setdefault(key, []).append(observation)

    findings: list[dict[str, Any]] = []
    for (image_digest_id, cve_id), rows in sorted(grouped.items()):
        digest_row = digests[image_digest_id]
        digest = str(digest_row.get("image_digest") or "")
        matched_deployments = sorted(
            by_digest.get(_scoped_container_digest(digest_row), ()),
            key=lambda row: str(row.get("deployment_id") or ""),
        )
        represented = len(
            {
                str(row.get("deployment_id") or "")
                for row in matched_deployments
            }
        )
        finding_unknown_reasons = unknown_reason_counts.copy()
        retained_count = len(
            retained_by_digest.get(_scoped_container_digest(digest_row), set())
        )
        if retained_count:
            finding_unknown_reasons["stale_workload_evidence"] = max(
                finding_unknown_reasons["stale_workload_evidence"], retained_count
            )
        unknown_count = max(finding_unknown_reasons.values(), default=0)
        total = represented + unknown_count
        severity = max(
            (
                str(row.get("severity") or "Unknown")
                for row in rows
            ),
            key=lambda value: _SEVERITY_SCORE.get(value.casefold(), 0.0),
        )
        risk_score = _SEVERITY_SCORE.get(severity.casefold(), 0.0)
        impact_score = 15.0 * represented
        exposure_id = "container-exposure:v1:" + hashlib.sha256(
            json.dumps(
                [image_digest_id, cve_id],
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        source_generations = sorted(
            {
                str(row.get("ingestion_run_id") or "")
                for row in rows
                if str(row.get("ingestion_run_id") or "")
            }
        )
        checkpoint_generations = sorted(
            {
                str(
                    row.get("effective_generation")
                    or row.get("attempted_generation")
                    or ""
                )
                for row in matched_deployments
                if str(
                    row.get("effective_generation")
                    or row.get("attempted_generation")
                    or ""
                )
            }
        )
        if not represented:
            checkpoint_generations = sorted(unknown_generation_values)
        findings.append(
            {
                "container_exposure_id": exposure_id,
                "contract_version": "1.0.0",
                "target_kind": "container_image",
                "tenant_id": str(rows[0].get("tenant_id") or ""),
                "subscription_id": str(
                    rows[0].get("subscription_id") or ""
                ),
                "registry_id": str(rows[0].get("registry_id") or ""),
                "logical_image_id": str(
                    rows[0].get("logical_image_id") or ""
                ),
                "image_digest_id": image_digest_id,
                "image_digest": digest,
                "cve_id": cve_id,
                "vulnerability_observation_ids": sorted(
                    {
                        str(
                            row.get("vulnerability_observation_id")
                            or ""
                        )
                        for row in rows
                    }
                ),
                "severity": severity,
                "risk_score": risk_score,
                "impact_score": impact_score,
                "priority_score": risk_score + impact_score,
                "deployment_state": (
                    "observed_exact_digest" if represented else "unknown"
                ),
                "workload_ids": [
                    str(row.get("deployment_id") or "")
                    for row in matched_deployments
                ],
                "workload_checkpoint_generations": (
                    checkpoint_generations
                ),
                "represented_workload_count": represented,
                "total_workload_count": total,
                "unknown_workload_count": unknown_count,
                "unknown_reason_counts": dict(
                    sorted(finding_unknown_reasons.items())
                ),
                # Plans 11/12 may enrich these only from exact durable
                # mappings. This projection never fabricates service context.
                "business_service_ids": [],
                "server_patch_eligible": False,
                "source_generations": source_generations,
                "observed_at": max(
                    str(row.get("observed_at") or "") for row in rows
                ),
            }
        )

    represented_total = sum(
        row["represented_workload_count"] for row in findings
    )
    retained_total = sum(len(items) for items in retained_by_digest.values())
    if retained_total:
        unknown_reason_counts["stale_workload_evidence"] = max(
            unknown_reason_counts["stale_workload_evidence"], retained_total
        )
    unknown_total = max(unknown_reason_counts.values(), default=0)
    return ContainerExposureProjection(
        findings=tuple(findings),
        coverage={
            "represented_workload_count": represented_total,
            "total_workload_count": represented_total + unknown_total,
            "unknown_workload_count": unknown_total,
            "unknown_reason_counts": dict(
                sorted(unknown_reason_counts.items())
            ),
        },
    )


def _validate_container_projection_inputs(
    digests: Mapping[str, Mapping[str, Any]],
    observations: Iterable[Mapping[str, Any]],
    deployments: Iterable[Mapping[str, Any]],
) -> None:
    digest_values = {_scoped_container_digest(row) for row in digests.values()}
    for observation in observations:
        if str(observation.get("target_kind") or "") != "container_image":
            raise ValueError(
                "Granular container projection received a non-image target kind"
            )
        image_digest_id = str(
            observation.get("image_digest_id") or ""
        )
        digest = digests.get(image_digest_id)
        if digest is None or _scoped_container_digest(digest) != _scoped_container_digest(
            observation
        ):
            raise ValueError(
                "Container vulnerability observation has conflicting digest evidence"
            )
    for deployment in deployments:
        if "carried_forward" in deployment and not isinstance(
            deployment["carried_forward"], bool
        ):
            raise TypeError("Container workload carried_forward must be boolean")
        digest_value = _scoped_container_digest(deployment)
        if digest_value not in digest_values:
            raise ValueError(
                "Container workload deployment references an unknown digest"
            )
        if str(deployment.get("unknown_reason") or ""):
            raise ValueError(
                "Unknown workload evidence cannot be projected as a deployment"
            )


def _scoped_container_digest(row: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(row.get("tenant_id") or "").strip().casefold(),
        str(row.get("subscription_id") or "").strip().casefold(),
        str(row.get("image_digest") or "").strip().casefold(),
    )


def observation_from_normalized(
    value: NormalizedExposure | Mapping[str, Any],
    *,
    generation_id: str,
    ingested_at: str,
    run_at: str = "",
    published_at: str = "",
) -> ExposureObservation:
    row = value.to_dict() if isinstance(value, NormalizedExposure) else dict(value)
    status = str(row.get("status") or "").strip().casefold()
    source_family = str(row.get("source_family") or "")
    event, succeeded = _event_for(
        status,
        source_family=source_family,
        operation_succeeded=row.get("operation_succeeded"),
    )
    provider_event_time = row.get("provider_event_time")
    if str(row.get("provider_event_time_quality") or "unknown") != "provider":
        provider_event_time = None
    return ExposureObservation.create(
        tenant_id=str(row.get("tenant_id") or ""),
        connection_id=str(row.get("connection_id") or ""),
        source_family=source_family,
        target_id=str(row.get("target_id") or ""),
        target_kind=str(row.get("target_kind") or ""),
        weakness_id=str(row.get("weakness_id") or ""),
        weakness_kind=str(row.get("weakness_kind") or ""),
        event=event,
        provider_operation_id=str(
            row.get("provider_operation_id") or row.get("source_id") or ""
        ),
        provider_status=str(row.get("provider_status") or status),
        operation_succeeded=succeeded,
        event_time=provider_event_time,
        source_sequence=str(row.get("source_sequence") or ""),
        source_generation=str(row.get("source_generation") or generation_id),
        ingested_at=ingested_at,
        run_at=run_at,
        published_at=published_at,
        enriched_at=str(row.get("enriched_at") or ""),
        payload=_identity_payload(row),
        title=str(row.get("title") or ""),
    )


def build_temporal_projection(
    values: Iterable[NormalizedExposure | Mapping[str, Any]],
    *,
    generation_id: str,
    ingested_at: str,
    run_at: str = "",
    published_at: str = "",
    existing_observations: Iterable[ExposureObservation | Mapping[str, Any]] = (),
) -> ExposureTemporalProjection:
    observations = [
        value
        if isinstance(value, ExposureObservation)
        else ExposureObservation.from_dict(value)
        for value in existing_observations
    ]
    observations.extend(
        observation_from_normalized(
            value,
            generation_id=generation_id,
            ingested_at=ingested_at,
            run_at=run_at,
            published_at=published_at,
        )
        for value in values
    )
    deduplicated: dict[str, ExposureObservation] = {}
    for observation in observations:
        previous = deduplicated.get(observation.observation_id)
        if previous is not None and previous.canonical_json() != observation.canonical_json():
            raise ValueError(
                "Conflicting immutable observation content for "
                f"{observation.observation_id}"
            )
        deduplicated[observation.observation_id] = observation
    ordered = tuple(deduplicated[key] for key in sorted(deduplicated))
    return ExposureTemporalProjection(
        observations=ordered,
        current=project_all(ordered, generation_id=generation_id),
        generation_id=generation_id,
    )


def project_exposure_gold(
    datasets: Mapping[str, Iterable[Mapping[str, Any]]],
    *,
    generation_id: str,
    projected_at: str,
    provenance_index: ExposureProvenanceIndex | None = None,
) -> ExposureGoldProjection:
    """Build the complete scoped Gold read model without provider access.

    ``provenance_index`` replaces the full ``silver_exposure_observations``
    history: it carries the same per-key provenance reduction in O(keys).
    """

    if not str(generation_id).strip():
        raise ValueError("Gold Exposure generation_id is required")
    projected = _utc_timestamp(projected_at, field="projected_at")
    observations = (
        []
        if provenance_index is not None
        else [
            dict(row)
            for row in datasets.get("silver_exposure_observations", ())
        ]
    )
    container_observations = [
        dict(row)
        for row in datasets.get(
            "silver_container_vulnerability_observations",
            (),
        )
    ]
    source_status = [
        dict(row) for row in datasets.get("metadata_source_status", ())
    ]
    authoritative_aum_connections = _authoritative_aum_connections(datasets)
    enrichments, invalid_enrichment_count = _durable_enrichment_rows(
        datasets.get("silver_exposure_enrichment", ())
    )
    observations_by_current_key: (
        Mapping[str, list[dict[str, Any]]] | ExposureProvenanceIndex
    )
    if provenance_index is not None:
        observations_by_current_key = provenance_index
    else:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for observation in observations:
            grouped.setdefault(
                str(observation.get("current_key") or ""),
                [],
            ).append(observation)
        observations_by_current_key = grouped
    container_observations_by_id = {
        str(
            observation.get("vulnerability_observation_id")
            or observation.get("resource_id")
            or ""
        ): observation
        for observation in container_observations
    }

    facts: list[dict[str, Any]] = []
    for row in datasets.get("gold_exposure_current", ()):
        if str(row.get("target_kind") or "").casefold() != "server":
            continue
        facts.extend(
            _server_gold_facts(
                dict(row),
                observations_by_current_key=observations_by_current_key,
                source_status=source_status,
                enrichments=enrichments,
                authoritative_aum_connections=authoritative_aum_connections,
                generation_id=generation_id,
                projected_at=projected,
            )
        )
    for row in datasets.get("gold_container_exposure_current", ()):
        facts.extend(
            _container_gold_facts(
                dict(row),
                observations_by_id=container_observations_by_id,
                source_status=source_status,
                enrichments=enrichments,
                generation_id=generation_id,
                projected_at=projected,
            )
        )
    facts.sort(key=lambda row: str(row["fact_id"]))

    scope_groups = _scope_groups(
        facts,
        source_status=source_status,
    )
    dimensions, facets = _dimensions_and_facets(
        scope_groups,
        generation_id=generation_id,
        projected_at=projected,
    )
    summaries = _summary_rows(
        scope_groups,
        datasets.get("silver_defender_secure_scores", ()),
        source_status=source_status,
        generation_id=generation_id,
        projected_at=projected,
    )
    evidence = _evidence_rows(
        facts,
        enrichments,
        generation_id=generation_id,
        projected_at=projected,
    )
    refs_by_fact: dict[str, list[str]] = {}
    for row in evidence:
        refs_by_fact.setdefault(str(row["fact_id"]), []).append(
            str(row["evidence_id"])
        )
    for fact in facts:
        refs = sorted(refs_by_fact.get(str(fact["fact_id"]), ()))
        fact["evidence_count"] = len(refs)
        fact["evidence_refs_json"] = _canonical_json(refs)

    tables = {
        GOLD_EXPOSURE_FACTS_TABLE: facts,
        GOLD_EXPOSURE_DIMENSIONS_TABLE: dimensions,
        GOLD_EXPOSURE_FACETS_TABLE: facets,
        GOLD_EXPOSURE_SUMMARIES_TABLE: summaries,
        GOLD_EXPOSURE_EVIDENCE_TABLE: evidence,
    }
    validate_exposure_gold(tables, generation_id=generation_id)
    canonical_exposures = {
        str(row.get("current_key") or "")
        for row in datasets.get("gold_exposure_current", ())
        if str(row.get("target_kind") or "").casefold() == "server"
        if str(row.get("current_key") or "")
    } | {
        str(row.get("container_exposure_id") or "")
        for row in datasets.get("gold_container_exposure_current", ())
        if str(row.get("container_exposure_id") or "")
    }
    projected_exposures = {
        str(row["exposure_id"]) for row in facts
    }
    reconciliation = {
        "status": (
            "reconciled"
            if canonical_exposures == projected_exposures
            else "failed"
        ),
        "canonical_exposure_count": len(canonical_exposures),
        "projected_exposure_count": len(projected_exposures),
        "fact_count": len(facts),
        "invalid_enrichment_count": invalid_enrichment_count,
        "table_row_counts": {
            table_name: len(rows) for table_name, rows in tables.items()
        },
    }
    if reconciliation["status"] != "reconciled":
        raise ValueError("Gold Exposure projection did not reconcile")
    return ExposureGoldProjection(
        facts=tuple(facts),
        dimensions=tuple(dimensions),
        facets=tuple(facets),
        summaries=tuple(summaries),
        evidence=tuple(evidence),
        generation_id=generation_id,
        projected_at=projected,
        reconciliation=reconciliation,
    )


def validate_exposure_gold(
    tables: Mapping[str, Iterable[Mapping[str, Any]]],
    *,
    generation_id: str,
) -> None:
    """Validate schemas, generation pinning, and table-local identities."""

    identity_fields = {
        GOLD_EXPOSURE_FACTS_TABLE: "fact_id",
        GOLD_EXPOSURE_DIMENSIONS_TABLE: "dimension_key",
        GOLD_EXPOSURE_FACETS_TABLE: "facet_key",
        GOLD_EXPOSURE_SUMMARIES_TABLE: "summary_key",
        GOLD_EXPOSURE_EVIDENCE_TABLE: "evidence_id",
    }
    for table_name in EXPOSURE_GOLD_TABLES:
        rows = [dict(row) for row in tables.get(table_name, ())]
        pa.Table.from_pylist(rows, schema=schema_for(table_name))
        identities = [str(row.get(identity_fields[table_name]) or "") for row in rows]
        if any(not identity for identity in identities):
            raise ValueError(f"{table_name} contains an empty identity")
        if len(identities) != len(set(identities)):
            raise ValueError(f"{table_name} contains duplicate identities")
        if any(
            str(row.get("read_model_generation_id") or "") != generation_id
            for row in rows
        ):
            raise ValueError(f"{table_name} mixes read-model generations")


def reconcile_exposure_gold(
    datasets: Mapping[str, Iterable[Mapping[str, Any]]],
    projection: ExposureGoldProjection,
    provenance_index: ExposureProvenanceIndex | None = None,
) -> dict[str, Any]:
    """Reconcile every projected key/count before publication can activate."""

    tables = projection.as_tables()
    validate_exposure_gold(tables, generation_id=projection.generation_id)
    projected_coordinates = {
        _fact_coordinate(row) for row in projection.facts
    }
    canonical_coordinates = _canonical_fact_coordinates(
        datasets, provenance_index=provenance_index
    )
    (
        authoritative_patch_expected,
        authoritative_patch_projected,
    ) = _authoritative_patch_reconciliation_coordinates(
        datasets,
        projection.facts,
    )
    projected_at = projection.projected_at
    source_status = [
        dict(row) for row in datasets.get("metadata_source_status", ())
    ]
    scope_groups = _scope_groups(
        list(projection.facts),
        source_status=source_status,
    )
    expected_dimensions, expected_facets = _dimensions_and_facets(
        scope_groups,
        generation_id=projection.generation_id,
        projected_at=projected_at,
    )
    expected_summaries = _summary_rows(
        scope_groups,
        datasets.get("silver_defender_secure_scores", ()),
        source_status=source_status,
        generation_id=projection.generation_id,
        projected_at=projected_at,
    )
    enrichments, invalid_enrichment_count = _durable_enrichment_rows(
        datasets.get("silver_exposure_enrichment", ())
    )
    expected_evidence = _evidence_rows(
        list(projection.facts),
        enrichments,
        generation_id=projection.generation_id,
        projected_at=projected_at,
    )
    fact_ids = {str(row["fact_id"]) for row in projection.facts}
    checks = {
        "fact_coordinates": projected_coordinates == canonical_coordinates,
        "authoritative_patch_snapshot": (
            authoritative_patch_projected == authoritative_patch_expected
        ),
        "dimensions": list(projection.dimensions) == expected_dimensions,
        "facets": list(projection.facets) == expected_facets,
        "summaries": list(projection.summaries) == expected_summaries,
        "evidence": list(projection.evidence) == expected_evidence,
        "evidence_foreign_keys": all(
            str(row["fact_id"]) in fact_ids for row in projection.evidence
        ),
        "generation_pin": all(
            str(row["read_model_generation_id"])
            == projection.generation_id
            for rows in tables.values()
            for row in rows
        ),
    }
    group_counts: Counter[str] = Counter()
    for row in projection.facts:
        group_counts[
            "|".join(
                (
                    str(row["connection_id"]),
                    str(row["target_kind"]),
                    str(row["source_family"]),
                    str(row["source_state"]),
                )
            )
        ] += 1
    manifest = {
        "status": "reconciled" if all(checks.values()) else "failed",
        "read_model_generation_id": projection.generation_id,
        "checks": checks,
        "canonical_fact_count": len(canonical_coordinates),
        "projected_fact_count": len(projected_coordinates),
        "canonical_exposure_count": len(
            {coordinate[2] for coordinate in canonical_coordinates}
        ),
        "projected_exposure_count": len(
            {
                str(row["exposure_id"]) for row in projection.facts
            }
        ),
        "invalid_enrichment_count": invalid_enrichment_count,
        "group_counts": dict(sorted(group_counts.items())),
        "table_row_counts": {
            table_name: len(rows) for table_name, rows in tables.items()
        },
    }
    manifest["reconciliation_hash"] = hashlib.sha256(
        _canonical_json(manifest).encode("utf-8")
    ).hexdigest()
    if manifest["status"] != "reconciled":
        failed = sorted(
            name for name, passed in checks.items() if not passed
        )
        raise ValueError(
            "Gold Exposure exact reconciliation failed: "
            + ", ".join(failed)
        )
    return manifest


def _canonical_fact_coordinates(
    datasets: Mapping[str, Iterable[Mapping[str, Any]]],
    provenance_index: ExposureProvenanceIndex | None = None,
) -> set[tuple[str, ...]]:
    observations_by_current_key: (
        Mapping[str, list[dict[str, Any]]] | ExposureProvenanceIndex
    )
    if provenance_index is not None:
        observations_by_current_key = provenance_index
    else:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for raw_observation in datasets.get("silver_exposure_observations", ()):
            observation = dict(raw_observation)
            grouped.setdefault(
                str(observation.get("current_key") or ""),
                [],
            ).append(observation)
        observations_by_current_key = grouped
    authoritative_aum_connections = _authoritative_aum_connections(datasets)
    coordinates: set[tuple[str, ...]] = set()
    for raw in datasets.get("gold_exposure_current", ()):
        row = dict(raw)
        if str(row.get("target_kind") or "").casefold() != "server":
            continue
        exposure_id = _required_text(row, "current_key")
        tenant_id = _required_text(row, "tenant_id")
        subscription_id = _required_text(row, "subscription_id")
        target_id = _required_text(row, "target_id")
        target_kind = _required_text(row, "target_kind").casefold()
        weakness_id = _required_text(row, "weakness_id").upper()
        source_states = {
            str(key).casefold(): value
            for key, value in _json_mapping(
                row.get("source_states_json"),
                default={},
            ).items()
        }
        families = {
            str(value).strip().casefold()
            for value in (
                *source_states,
                *(row.get("active_source_families") or ()),
            )
            if str(value).strip()
        }
        for source_family in families:
            provenance = _server_family_provenance(
                observations_by_current_key,
                row,
                exposure_id=exposure_id,
                source_family=source_family,
                authoritative_aum_connections=authoritative_aum_connections,
            )
            if provenance is None:
                raise ValueError(
                    f"Exposure {exposure_id} has no scoped observation"
                )
            latest = provenance[0]
            connection_id = _required_text(latest, "connection_id")
            coordinates.add(
                (
                    _scope_key(
                        tenant_id,
                        subscription_id=subscription_id,
                        connection_id=connection_id,
                    ),
                    connection_id,
                    exposure_id,
                    target_kind,
                    target_id,
                    weakness_id,
                    source_family,
                    str(
                        source_states.get(source_family)
                        or row.get("state")
                        or "unknown"
                    ).casefold(),
                )
            )

    container_observations = [
        dict(row)
        for row in datasets.get(
            "silver_container_vulnerability_observations",
            (),
        )
    ]
    container_observations_by_id = {
        str(
            observation.get("vulnerability_observation_id")
            or observation.get("resource_id")
            or ""
        ): observation
        for observation in container_observations
    }
    for raw in datasets.get("gold_container_exposure_current", ()):
        row = dict(raw)
        tenant_id = _required_text(row, "tenant_id")
        subscription_id = _required_text(row, "subscription_id")
        observation_ids = {
            str(value)
            for value in row.get("vulnerability_observation_ids") or ()
        }
        sources = {
            (
                _required_text(observation, "connection_id"),
                _required_text(
                    observation, "source_family"
                ).casefold(),
            )
            for observation_id in observation_ids
            if (
                observation := container_observations_by_id.get(
                    observation_id
                )
            )
        }
        if not sources:
            raise ValueError(
                "Container Exposure has no scoped source observation"
            )
        for connection_id, source_family in sources:
            coordinates.add(
                (
                    _scope_key(
                        tenant_id,
                        subscription_id=subscription_id,
                        connection_id=connection_id,
                    ),
                    connection_id,
                    _required_text(row, "container_exposure_id"),
                    "container_image",
                    str(
                        row.get("image_digest_id")
                        or row.get("image_digest")
                        or ""
                    ),
                    _required_text(row, "cve_id").upper(),
                    source_family,
                    "active",
                )
            )
    return coordinates


def _fact_coordinate(row: Mapping[str, Any]) -> tuple[str, ...]:
    return (
        str(row.get("scope_key") or ""),
        str(row.get("connection_id") or ""),
        str(row.get("exposure_id") or ""),
        str(row.get("target_kind") or ""),
        str(row.get("target_id") or ""),
        str(row.get("weakness_id") or ""),
        str(row.get("source_family") or ""),
        str(row.get("source_state") or ""),
    )


def _server_family_provenance(
    observations_by_current_key: (
        Mapping[str, list[dict[str, Any]]] | ExposureProvenanceIndex
    ),
    current: Mapping[str, Any],
    *,
    exposure_id: str,
    source_family: str,
    authoritative_aum_connections: Mapping[tuple[str, str, str], str],
) -> tuple[Mapping[str, Any], Iterable[str]] | None:
    """Return ``(provenance row, casefolded family strings)`` or ``None``.

    ``None`` means the key has no observation for the family. The history
    mapping and the O(keys) provenance index select identically.
    """

    if isinstance(observations_by_current_key, ExposureProvenanceIndex):
        authoritative_connection = None
        if evidence_family(source_family) == "aum":
            authoritative_connection = authoritative_aum_connections.get(
                (
                    _required_text(current, "tenant_id").casefold(),
                    _required_text(current, "subscription_id").casefold(),
                    _required_text(current, "current_key"),
                )
            )
        return observations_by_current_key.select(
            exposure_id,
            source_family,
            authoritative_connection=authoritative_connection,
            projection_generation=str(
                current.get("projection_generation_id") or ""
            ),
        )
    family_observations = [
        row
        for row in observations_by_current_key.get(exposure_id, ())
        if _matches_source_family(row, source_family)
    ]
    if not family_observations:
        return None
    latest = _select_server_provenance(
        current,
        source_family=source_family,
        observations=family_observations,
        authoritative_aum_connections=authoritative_aum_connections,
    )
    return latest, {
        str(row.get("source_family") or "").casefold()
        for row in family_observations
        if str(row.get("source_family") or "").strip()
    }


def _server_gold_facts(
    current: dict[str, Any],
    *,
    observations_by_current_key: (
        Mapping[str, list[dict[str, Any]]] | ExposureProvenanceIndex
    ),
    source_status: list[dict[str, Any]],
    enrichments: list[dict[str, Any]],
    authoritative_aum_connections: Mapping[tuple[str, str, str], str],
    generation_id: str,
    projected_at: str,
) -> list[dict[str, Any]]:
    exposure_id = _required_text(current, "current_key")
    tenant_id = _required_text(current, "tenant_id")
    subscription_id = _required_text(current, "subscription_id")
    target_id = _required_text(current, "target_id")
    target_kind = _required_text(current, "target_kind").casefold()
    weakness_id = _required_text(current, "weakness_id").upper()
    weakness_kind = _required_text(current, "weakness_kind").casefold()
    source_states = {
        str(key).casefold(): value
        for key, value in _json_mapping(
            current.get("source_states_json"),
            default={},
        ).items()
    }
    families = sorted(
        {
            str(value).strip().casefold()
            for value in (
                *source_states,
                *(current.get("active_source_families") or ()),
            )
            if str(value).strip()
        }
    )
    if not families:
        raise ValueError(f"Exposure {exposure_id} has no source family")

    facts: list[dict[str, Any]] = []
    for source_family in families:
        provenance = _server_family_provenance(
            observations_by_current_key,
            current,
            exposure_id=exposure_id,
            source_family=source_family,
            authoritative_aum_connections=authoritative_aum_connections,
        )
        if provenance is None:
            raise ValueError(
                f"Exposure {exposure_id} has no observation for {source_family}"
            )
        latest, family_source_families = provenance
        connection_id = _required_text(latest, "connection_id")
        authoritative_aum = (
            evidence_family(source_family) == "aum"
            and authoritative_aum_connections.get(
                (
                    tenant_id.casefold(),
                    subscription_id.casefold(),
                    exposure_id,
                )
            )
            == connection_id.casefold()
        )
        source_generation_id = (
            str(current.get("projection_generation_id") or "")
            if authoritative_aum
            else str(
                latest.get("source_generation")
                or current.get("projection_generation_id")
                or ""
            )
        )
        payload = _json_mapping(latest.get("payload_json"), default={})
        severity = str(
            payload.get("severity")
            or current.get("severity")
            or "Unknown"
        ).strip()
        recommendation = _safe_text(
            payload.get("recommendation")
            or current.get("recommendation")
        )
        finding_title = _safe_text(
            latest.get("title")
            or payload.get("title")
            or current.get("title")
        )
        status = _matching_source_status(
            source_status,
            tenant_id=tenant_id,
            subscription_id=subscription_id,
            connection_id=connection_id,
            source_families=family_source_families,
        )
        scope_key = _scope_key(
            tenant_id,
            subscription_id=subscription_id,
            connection_id=connection_id,
        )
        source_state = str(
            source_states.get(source_family)
            or current.get("state")
            or "unknown"
        ).casefold()
        sla = _sla_fields(current, projected_at=projected_at)
        facts.append(
            _fact_row(
                generation_id=generation_id,
                projected_at=projected_at,
                tenant_id=tenant_id,
                subscription_id=subscription_id,
                connection_id=connection_id,
                scope_key=scope_key,
                exposure_id=exposure_id,
                target_id=target_id,
                target_kind=target_kind,
                weakness_id=weakness_id,
                weakness_kind=weakness_kind,
                source_family=source_family,
                source_state=source_state,
                current_state=str(current.get("state") or "unknown").casefold(),
                active=bool(current.get("active")),
                severity=severity,
                priority_score=float(
                    current.get("priority_score")
                    or _SEVERITY_SCORE.get(severity.casefold(), 0.0)
                ),
                recommendation=recommendation,
                finding_title=finding_title,
                source_status=str(
                    status.get("state")
                    or status.get("status")
                    or "unknown"
                ),
                completeness=str(
                    status.get("completeness")
                    or _completeness_for_status(
                        status.get("state") or status.get("status")
                    )
                ),
                source_generation_id=source_generation_id,
                source_observation_id=str(
                    latest.get("observation_id")
                    or latest.get("resource_id")
                    or ""
                ),
                detail_path=_detail_path(weakness_kind, weakness_id),
                sla=sla,
            )
        )
    return facts


def _select_server_provenance(
    current: Mapping[str, Any],
    *,
    source_family: str,
    observations: list[dict[str, Any]],
    authoritative_aum_connections: Mapping[tuple[str, str, str], str],
) -> dict[str, Any]:
    candidates = list(observations)
    if evidence_family(source_family) == "aum":
        authoritative_connection = authoritative_aum_connections.get(
            (
                _required_text(current, "tenant_id").casefold(),
                _required_text(current, "subscription_id").casefold(),
                _required_text(current, "current_key"),
            )
        )
        if authoritative_connection:
            candidates = [
                row
                for row in candidates
                if str(row.get("connection_id") or "").casefold()
                == authoritative_connection
            ]
            if not candidates:
                raise ValueError(
                    "Authoritative patch snapshot has no matching observation"
                )
    projection_generation = str(
        current.get("projection_generation_id") or ""
    )
    current_generation = [
        row
        for row in candidates
        if projection_generation
        and str(row.get("source_generation") or "") == projection_generation
    ]
    if current_generation:
        candidates = current_generation

    def ordering(row: Mapping[str, Any]) -> tuple[str, str, str]:
        return (
            str(row.get("event_time") or ""),
            str(row.get("source_sequence") or ""),
            str(row.get("ingested_at") or ""),
        )

    best_order = max(ordering(row) for row in candidates)
    tied = [row for row in candidates if ordering(row) == best_order]
    provenance = {
        (
            str(row.get("connection_id") or "").casefold(),
            str(row.get("source_generation") or ""),
            str(row.get("payload_json") or ""),
        )
        for row in tied
    }
    if len(provenance) != 1:
        raise ValueError(
            "Server Exposure provenance is ambiguous at the current projection"
        )
    return tied[0]


def _authoritative_aum_connections(
    datasets: Mapping[str, Iterable[Mapping[str, Any]]],
) -> dict[tuple[str, str, str], str]:
    authoritative_scopes = _authoritative_patch_scopes(datasets)
    if not authoritative_scopes:
        return {}
    connections: dict[tuple[str, str, str], str] = {}
    for raw in datasets.get("silver_patch_snapshot_findings", ()):
        row = dict(raw)
        scope = _patch_scope(row)
        generation = authoritative_scopes.get(scope)
        if generation is None or str(row.get("ingestion_run_id") or "") != generation:
            continue
        if str(row.get("status") or "").strip().casefold() not in {
            "missing",
            "installation_failed",
            "failed",
        }:
            continue
        target_id = _required_text(row, "target_resource_id")
        weakness_id = _required_text(row, "kb_id")
        key = (
            scope[0],
            scope[1],
            current_key_for(
                tenant_id=scope[0],
                target_id=target_id,
                target_kind="server",
                weakness_kind="kb",
                weakness_id=weakness_id,
            ),
        )
        previous = connections.get(key)
        if previous is not None and previous != scope[2]:
            raise ValueError(
                "Authoritative patch snapshot has ambiguous connection membership"
            )
        connections[key] = scope[2]
    return connections


def _authoritative_patch_scopes(
    datasets: Mapping[str, Iterable[Mapping[str, Any]]],
) -> dict[tuple[str, str, str], str]:
    scopes: dict[tuple[str, str, str], str] = {}
    descriptors: dict[tuple[str, str, str], tuple[str, ...]] = {}
    for raw in datasets.get("metadata_patch_snapshot", ()):
        row = dict(raw)
        scope = _patch_scope(row)
        generation = _required_text(row, "ingestion_run_id")
        descriptor = (
            generation,
            str(row.get("status") or "").casefold(),
            str(row.get("completeness") or "").casefold(),
            str(row.get("freshness") or "").casefold(),
        )
        previous = descriptors.get(scope)
        if previous is not None and previous != descriptor:
            raise ValueError(
                "Authoritative patch snapshot scope identity is ambiguous"
            )
        descriptors[scope] = descriptor
        if (
            descriptor[1] == "succeeded"
            and descriptor[2] in {"complete", "healthy-empty"}
            and descriptor[3] in {"fresh", "current"}
        ):
            scopes[scope] = generation
    return scopes


def aum_legacy_retirement_coverage(
    datasets: Mapping[str, Iterable[Mapping[str, Any]]],
) -> AumLegacyRetirementCoverage:
    """Resolve legacy retirement only from complete sibling or explicit ownership."""

    metadata = [
        dict(row) for row in datasets.get("metadata_patch_snapshot", ())
    ]
    authoritative_scopes = _authoritative_patch_scopes(datasets)
    all_scopes = {_patch_scope(row) for row in metadata}
    scopes_by_subscription: dict[
        tuple[str, str],
        set[tuple[str, str, str]],
    ] = {}
    for scope in all_scopes:
        scopes_by_subscription.setdefault(scope[:2], set()).add(scope)
    fully_authoritative = frozenset(
        subscription_scope
        for subscription_scope, scopes in scopes_by_subscription.items()
        if scopes and scopes <= authoritative_scopes.keys()
    )

    replacement_owners: dict[
        tuple[str, str, str],
        tuple[str, str, str],
    ] = {}
    for row in metadata:
        owner_scope = _patch_scope(row)
        if owner_scope not in authoritative_scopes:
            continue
        replaced_connection = _replaced_legacy_connection(row)
        if not replaced_connection:
            continue
        legacy_scope = (*owner_scope[:2], replaced_connection)
        previous = replacement_owners.get(legacy_scope)
        if previous is not None and previous != owner_scope:
            raise ValueError("Legacy AUM replacement ownership is ambiguous")
        replacement_owners[legacy_scope] = owner_scope
    return AumLegacyRetirementCoverage(
        fully_authoritative_subscriptions=fully_authoritative,
        mapped_legacy_scopes=frozenset(replacement_owners),
    )


def _replaced_legacy_connection(row: Mapping[str, Any]) -> str:
    values = {
        str(row.get(field) or "").strip().casefold()
        for field in (
            "replaces_legacy_connection_id",
            "replacesLegacyConnectionId",
            "legacy_connection_id",
            "legacyConnectionId",
        )
        if str(row.get(field) or "").strip()
    }
    if len(values) > 1:
        raise ValueError("Legacy AUM replacement identity is ambiguous")
    if not values:
        return ""
    connection_id = next(iter(values))
    if not connection_id.startswith("legacy:"):
        raise ValueError("Legacy AUM replacement identity must start with 'legacy:'")
    return connection_id


def _patch_scope(row: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        _required_text(row, "tenant_id").casefold(),
        _required_text(row, "subscription_id").casefold(),
        _required_text(row, "connection_id").casefold(),
    )


def _authoritative_patch_reconciliation_coordinates(
    datasets: Mapping[str, Iterable[Mapping[str, Any]]],
    facts: Iterable[Mapping[str, Any]],
) -> tuple[set[tuple[str, ...]], set[tuple[str, ...]]]:
    authoritative_scopes = _authoritative_patch_scopes(datasets)
    if not authoritative_scopes:
        return set(), set()
    expected: set[tuple[str, ...]] = set()
    for raw in datasets.get("silver_patch_snapshot_findings", ()):
        row = dict(raw)
        scope = _patch_scope(row)
        generation = authoritative_scopes.get(scope)
        if generation is None or str(row.get("ingestion_run_id") or "") != generation:
            continue
        if str(row.get("status") or "").strip().casefold() not in {
            "missing",
            "installation_failed",
            "failed",
        }:
            continue
        target_id = _required_text(row, "target_resource_id").casefold()
        weakness_id = _required_text(row, "kb_id").upper()
        expected.add(
            (
                *scope,
                current_key_for(
                    tenant_id=scope[0],
                    target_id=target_id,
                    target_kind="server",
                    weakness_kind="kb",
                    weakness_id=weakness_id,
                ),
                target_id,
                weakness_id,
            )
        )

    legacy_retirement = aum_legacy_retirement_coverage(datasets)
    authoritative_connections = set(authoritative_scopes)
    projected: set[tuple[str, ...]] = set()
    for fact in facts:
        if (
            str(fact.get("target_kind") or "").casefold() != "server"
            or evidence_family(str(fact.get("source_family") or "")) != "aum"
            or not bool(fact.get("active"))
        ):
            continue
        tenant_id = str(fact.get("tenant_id") or "").casefold()
        subscription_id = str(fact.get("subscription_id") or "").casefold()
        connection_id = str(fact.get("connection_id") or "").casefold()
        if connection_id.startswith("legacy:"):
            if not legacy_retirement.retires(
                tenant_id=tenant_id,
                subscription_id=subscription_id,
                connection_id=connection_id,
            ):
                continue
        elif (
            tenant_id,
            subscription_id,
            connection_id,
        ) not in authoritative_connections:
            continue
        projected.add(
            (
                tenant_id,
                subscription_id,
                connection_id,
                str(fact.get("exposure_id") or ""),
                str(fact.get("target_id") or "").casefold(),
                str(fact.get("weakness_id") or "").upper(),
            )
        )
    return expected, projected


def _matches_source_family(
    observation: Mapping[str, Any],
    source_family: str,
) -> bool:
    observed = str(observation.get("source_family") or "").casefold()
    expected = source_family.casefold()
    return (
        observed == expected
        or evidence_family(observed) == evidence_family(expected)
    )


def _container_gold_facts(
    current: dict[str, Any],
    *,
    observations_by_id: Mapping[str, dict[str, Any]],
    source_status: list[dict[str, Any]],
    enrichments: list[dict[str, Any]],
    generation_id: str,
    projected_at: str,
) -> list[dict[str, Any]]:
    del enrichments
    exposure_id = _required_text(current, "container_exposure_id")
    tenant_id = _required_text(current, "tenant_id")
    subscription_id = _required_text(current, "subscription_id")
    weakness_id = _required_text(current, "cve_id").upper()
    observation_ids = {
        str(value)
        for value in current.get("vulnerability_observation_ids") or ()
    }
    related = [
        observations_by_id[observation_id]
        for observation_id in observation_ids
        if observation_id in observations_by_id
    ]
    if not related:
        raise ValueError(
            f"Container exposure {exposure_id} has no scoped observation"
        )
    sources = sorted(
        {
            (
                _required_text(row, "connection_id"),
                _required_text(row, "source_family").casefold(),
            )
            for row in related
        }
    )
    facts: list[dict[str, Any]] = []
    for connection_id, source_family in sources:
        latest = max(
            (
                row
                for row in related
                if str(row.get("connection_id")) == connection_id
                and str(row.get("source_family")).casefold() == source_family
            ),
            key=lambda row: str(
                row.get("observed_at")
                or row.get("timestamp")
                or row.get("resource_id")
                or ""
            ),
        )
        status = _matching_source_status(
            source_status,
            tenant_id=tenant_id,
            subscription_id=subscription_id,
            connection_id=connection_id,
            source_families={source_family},
        )
        scope_key = _scope_key(
            tenant_id,
            subscription_id=subscription_id,
            connection_id=connection_id,
        )
        facts.append(
            _fact_row(
                generation_id=generation_id,
                projected_at=projected_at,
                tenant_id=tenant_id,
                subscription_id=subscription_id,
                connection_id=connection_id,
                scope_key=scope_key,
                exposure_id=exposure_id,
                target_id=str(
                    current.get("image_digest_id")
                    or current.get("image_digest")
                    or ""
                ),
                target_kind="container_image",
                weakness_id=weakness_id,
                weakness_kind="cve",
                source_family=source_family,
                source_state="active",
                current_state="active",
                active=True,
                severity=str(current.get("severity") or "Unknown"),
                priority_score=float(current.get("priority_score") or 0.0),
                recommendation="",
                finding_title="",
                source_status=str(
                    status.get("state")
                    or status.get("status")
                    or "unknown"
                ),
                completeness=str(
                    status.get("completeness")
                    or _completeness_for_status(
                        status.get("state") or status.get("status")
                    )
                ),
                source_generation_id=str(
                    (current.get("source_generations") or [""])[-1]
                ),
                source_observation_id=str(
                    latest.get("vulnerability_observation_id")
                    or latest.get("resource_id")
                    or ""
                ),
                detail_path=_detail_path("cve", weakness_id),
                sla={
                    "sla_state": "indeterminate",
                    "sla_age_seconds": None,
                    "sla_target_seconds": None,
                    "sla_due_at": None,
                    "sla_overdue": None,
                },
                registry_id=str(current.get("registry_id") or ""),
                logical_image_id=str(current.get("logical_image_id") or ""),
                image_digest_id=str(current.get("image_digest_id") or ""),
                image_digest=str(current.get("image_digest") or ""),
                deployment_state=str(
                    current.get("deployment_state") or "unknown"
                ),
                represented_workload_count=int(
                    current.get("represented_workload_count") or 0
                ),
                total_workload_count=int(
                    current.get("total_workload_count") or 0
                ),
                unknown_workload_count=int(
                    current.get("unknown_workload_count") or 0
                ),
            )
        )
    return facts


def _fact_row(
    *,
    generation_id: str,
    projected_at: str,
    tenant_id: str,
    subscription_id: str,
    connection_id: str,
    scope_key: str,
    exposure_id: str,
    target_id: str,
    target_kind: str,
    weakness_id: str,
    weakness_kind: str,
    source_family: str,
    source_state: str,
    current_state: str,
    active: bool,
    severity: str,
    priority_score: float,
    recommendation: str,
    finding_title: str,
    source_status: str,
    completeness: str,
    source_generation_id: str,
    source_observation_id: str,
    detail_path: str,
    sla: Mapping[str, Any],
    registry_id: str = "",
    logical_image_id: str = "",
    image_digest_id: str = "",
    image_digest: str = "",
    deployment_state: str = "",
    represented_workload_count: int = 0,
    total_workload_count: int = 0,
    unknown_workload_count: int = 0,
) -> dict[str, Any]:
    fact_id = _stable_id(
        "gold-exposure-fact:v1",
        tenant_id,
        subscription_id,
        connection_id,
        target_kind,
        target_id,
        weakness_kind,
        weakness_id,
        source_family,
        source_state,
        generation_id,
    )
    rank = _SEVERITY_RANK.get(severity.casefold(), 0)
    return {
        **_base_row(
            fact_id,
            tenant_id=tenant_id,
            subscription_id=subscription_id,
            generation_id=generation_id,
            projected_at=projected_at,
        ),
        "fact_id": fact_id,
        "scope_key": scope_key,
        "read_model_generation_id": generation_id,
        "connection_id": connection_id,
        "exposure_id": exposure_id,
        "target_id": target_id,
        "target_kind": target_kind,
        "weakness_id": weakness_id,
        "weakness_kind": weakness_kind,
        "source_family": source_family,
        "source_state": source_state,
        "current_state": current_state,
        "active": active,
        "severity": severity,
        "priority_score": priority_score,
        **dict(sla),
        "recommendation": recommendation,
        "finding_title": finding_title,
        "registry_id": registry_id,
        "logical_image_id": logical_image_id,
        "image_digest_id": image_digest_id,
        "image_digest": image_digest,
        "deployment_state": deployment_state,
        "represented_workload_count": represented_workload_count,
        "total_workload_count": total_workload_count,
        "unknown_workload_count": unknown_workload_count,
        "source_status": source_status,
        "completeness": completeness,
        "source_generation_id": source_generation_id,
        "source_observation_id": source_observation_id,
        "evidence_count": 0,
        "evidence_refs_json": "[]",
        "detail_path": detail_path,
        "ordering_priority_score": priority_score,
        "ordering_severity_rank": rank,
        "ordering_target_id": target_id,
    }


def _dimensions_and_facets(
    scope_groups: Mapping[
        tuple[str, str, str, str], list[dict[str, Any]]
    ],
    *,
    generation_id: str,
    projected_at: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    dimensions: list[dict[str, Any]] = []
    facets: list[dict[str, Any]] = []
    for scope, rows in sorted(scope_groups.items()):
        scope_kind, tenant_id, subscription_id, connection_id = scope
        scope_key = _scope_key(
            tenant_id,
            subscription_id=subscription_id,
            connection_id=connection_id,
        )
        for dimension_name in _FACET_DIMENSIONS:
            values = sorted(
                {
                    str(row.get(dimension_name) or "unknown")
                    for row in rows
                },
                key=lambda value: value.casefold(),
            )
            for value in values:
                matching = [
                    row
                    for row in rows
                    if str(row.get(dimension_name) or "unknown") == value
                ]
                numeric = (
                    float(_SEVERITY_RANK.get(value.casefold(), 0))
                    if dimension_name == "severity"
                    else None
                )
                key = _stable_id(
                    "gold-exposure-dimension:v1",
                    scope_key,
                    dimension_name,
                    value,
                    generation_id,
                )
                common = {
                    **_base_row(
                        key,
                        tenant_id=tenant_id,
                        subscription_id=subscription_id,
                        generation_id=generation_id,
                        projected_at=projected_at,
                    ),
                    "scope_key": scope_key,
                    "scope_kind": scope_kind,
                    "read_model_generation_id": generation_id,
                    "dimension_name": dimension_name,
                    "dimension_value": value,
                    "display_value": value,
                    "raw_order_text": value,
                    "raw_order_numeric": numeric,
                }
                dimensions.append({**common, "dimension_key": key})
                unique = _unique_exposure_rows(matching)
                facets.append(
                    {
                        **common,
                        "resource_id": key,
                        "change_version": key,
                        "facet_key": key,
                        "exposure_count": len(unique),
                        "fact_count": len(matching),
                        "represented_workload_count": sum(
                            int(row["represented_workload_count"])
                            for row in unique
                        ),
                        "total_workload_count": sum(
                            int(row["total_workload_count"])
                            for row in unique
                        ),
                        "unknown_workload_count": sum(
                            int(row["unknown_workload_count"])
                            for row in unique
                        ),
                        "count_unit": "count",
                    }
                )
    dimensions.sort(key=lambda row: str(row["dimension_key"]))
    facets.sort(key=lambda row: str(row["facet_key"]))
    return dimensions, facets


def _summary_rows(
    scope_groups: Mapping[
        tuple[str, str, str, str], list[dict[str, Any]]
    ],
    secure_scores: Iterable[Mapping[str, Any]],
    *,
    source_status: Iterable[Mapping[str, Any]],
    generation_id: str,
    projected_at: str,
) -> list[dict[str, Any]]:
    latest_scores = _latest_secure_scores(secure_scores)
    authorized_subscriptions: dict[str, set[str]] = {}
    for row in (
        *(
            fact
            for rows in scope_groups.values()
            for fact in rows
        ),
        *(dict(status) for status in source_status),
    ):
        tenant = str(row.get("tenant_id") or "").casefold()
        subscription = str(row.get("subscription_id") or "").casefold()
        if tenant and subscription:
            authorized_subscriptions.setdefault(tenant, set()).add(
                subscription
            )
    summaries: list[dict[str, Any]] = []
    for scope, rows in sorted(scope_groups.items()):
        scope_kind, tenant_id, subscription_id, connection_id = scope
        scope_key = _scope_key(
            tenant_id,
            subscription_id=subscription_id,
            connection_id=connection_id,
        )
        unique = _unique_exposure_rows(rows)
        subscriptions = (
            authorized_subscriptions.get(tenant_id.casefold(), set())
            if scope_kind == "tenant"
            else {subscription_id.casefold()}
        )
        selected_scores = [
            score
            for (score_tenant, score_subscription), score in latest_scores.items()
            if score_tenant == tenant_id.casefold()
            and score_subscription in subscriptions
        ]
        current_score = sum(score[0] for score in selected_scores)
        max_score = sum(score[1] for score in selected_scores)
        percentage = (
            current_score / max_score * 100.0 if max_score > 0 else None
        )
        key = _stable_id(
            "gold-exposure-summary:v1",
            scope_key,
            generation_id,
        )
        summaries.append(
            {
                **_base_row(
                    key,
                    tenant_id=tenant_id,
                    subscription_id=subscription_id,
                    generation_id=generation_id,
                    projected_at=projected_at,
                ),
                "summary_key": key,
                "scope_key": scope_key,
                "scope_kind": scope_kind,
                "read_model_generation_id": generation_id,
                "connection_id": connection_id,
                "exposure_count": len(unique),
                "fact_count": len(rows),
                "active_exposure_count": sum(
                    bool(row["active"]) for row in unique
                ),
                "server_exposure_count": sum(
                    row["target_kind"] == "server" for row in unique
                ),
                "container_exposure_count": sum(
                    row["target_kind"] == "container_image"
                    for row in unique
                ),
                "sla_overdue_count": sum(
                    row["sla_overdue"] is True for row in unique
                ),
                "sla_indeterminate_count": sum(
                    row["sla_state"] == "indeterminate" for row in unique
                ),
                "represented_workload_count": sum(
                    int(row["represented_workload_count"]) for row in unique
                ),
                "total_workload_count": sum(
                    int(row["total_workload_count"]) for row in unique
                ),
                "unknown_workload_count": sum(
                    int(row["unknown_workload_count"]) for row in unique
                ),
                "secure_score_current": (
                    current_score if selected_scores else None
                ),
                "secure_score_max": max_score if selected_scores else None,
                "secure_score_percentage": percentage,
                "count_unit": "count",
                "duration_unit": "seconds",
                "percentage_unit": "percent",
            }
        )
    return sorted(summaries, key=lambda row: str(row["summary_key"]))


def _evidence_rows(
    facts: list[dict[str, Any]],
    enrichments: list[dict[str, Any]],
    *,
    generation_id: str,
    projected_at: str,
) -> list[dict[str, Any]]:
    evidence: list[dict[str, Any]] = []
    enrichments_by_identifier: dict[str, list[dict[str, Any]]] = {}
    for record in enrichments:
        enrichments_by_identifier.setdefault(
            str(record["identifier"]),
            [],
        ).append(record)
    for fact in facts:
        identifiers = {str(fact["weakness_id"]).upper()}
        if str(fact["weakness_kind"]).casefold() == "kb":
            for identifier in tuple(identifiers):
                for record in enrichments_by_identifier.get(identifier, ()):
                    if record["source"] != "msrc":
                        continue
                    identifiers.update(
                        str(value).upper()
                        for value in (
                            record["payload"].get("cve_ids", ())
                            if isinstance(record["payload"], Mapping)
                            else ()
                        )
                    )
        for identifier in sorted(identifiers):
            for record in enrichments_by_identifier.get(identifier, ()):
                evidence_id = _stable_id(
                    "gold-exposure-evidence:v1",
                    fact["fact_id"],
                    record["enrichment_key"],
                    generation_id,
                )
                payload = record.get("payload")
                evidence.append(
                    {
                        **_base_row(
                            evidence_id,
                            tenant_id=str(fact["tenant_id"]),
                            subscription_id=str(fact["subscription_id"]),
                            generation_id=generation_id,
                            projected_at=projected_at,
                        ),
                        "evidence_id": evidence_id,
                        "scope_key": fact["scope_key"],
                        "read_model_generation_id": generation_id,
                        "fact_id": fact["fact_id"],
                        "exposure_id": fact["exposure_id"],
                        "source": record["source"],
                        "identifier": record["identifier"],
                        "status": record["status"],
                        "stale": bool(record["stale"]),
                        "lkg_available": payload is not None,
                        "safe_error_code": record["safe_error_code"],
                        "payload_version": record["payload_version"],
                        "provenance_hash": record["provenance_hash"],
                        "request_hash": record["request_hash"],
                        "attempted_at": record["attempted_at"],
                        "succeeded_at": record["succeeded_at"],
                        "source_at": record["source_at"],
                        "enriched_at": record["enriched_at"],
                        "payload_json": _canonical_json(payload),
                    }
                )
    return sorted(evidence, key=lambda row: str(row["evidence_id"]))


def _durable_enrichment_rows(
    rows: Iterable[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    valid: list[dict[str, Any]] = []
    invalid = 0
    for raw in rows:
        try:
            source = canonical_enrichment_source(raw.get("source"))
            identifier = canonical_enrichment_identifier(
                source, raw.get("identifier")
            )
            payload_value = raw.get("payload")
            if payload_value is None and "payload_json" in raw:
                payload_value = json.loads(
                    str(raw.get("payload_json") or "null")
                )
            payload = (
                sanitize_enrichment_payload(payload_value)
                if payload_value is not None
                else None
            )
            payload_version = _required_text(raw, "payload_version")
            if len(payload_version) > 64:
                raise ValueError("invalid enrichment payload version")
            provenance_hash = str(raw.get("provenance_hash") or "")
            if payload is not None:
                expected_hash = enrichment_provenance_hash(
                    source,
                    identifier,
                    payload,
                    source_at=(
                        str(raw["source_at"])
                        if raw.get("source_at")
                        else None
                    ),
                    payload_version=payload_version,
                )
                if provenance_hash != expected_hash:
                    raise ValueError("enrichment provenance mismatch")
            elif provenance_hash:
                raise ValueError("empty enrichment has provenance")
            status = str(raw.get("status") or "")
            safe_error_code = str(raw.get("safe_error_code") or "")
            if safe_error_code not in _SAFE_ENRICHMENT_ERROR_CODES:
                raise ValueError("unsafe enrichment error code")
            if status not in {"succeeded", "failed"}:
                raise ValueError("invalid enrichment status")
            if status == "succeeded" and safe_error_code:
                raise ValueError("successful enrichment has an error")
            if status == "failed" and not safe_error_code:
                raise ValueError("failed enrichment lacks a safe error")
            request_hash = str(raw.get("request_hash") or "")
            if (
                len(request_hash) != 64
                or any(char not in "0123456789abcdef" for char in request_hash)
            ):
                raise ValueError("invalid enrichment request hash")
            stale = raw.get("stale")
            if not isinstance(stale, bool):
                raise TypeError("invalid enrichment stale flag")
            valid.append(
                {
                    "enrichment_key": f"{source}|{identifier}",
                    "source": source,
                    "identifier": identifier,
                    "payload": payload,
                    "payload_version": payload_version,
                    "provenance_hash": provenance_hash,
                    "request_hash": request_hash,
                    "attempted_at": _utc_timestamp(
                        raw.get("attempted_at"), field="attempted_at"
                    ),
                    "succeeded_at": _optional_timestamp(
                        raw.get("succeeded_at"), field="succeeded_at"
                    ),
                    "source_at": _source_date_or_timestamp(
                        raw.get("source_at")
                    ),
                    "enriched_at": _optional_timestamp(
                        raw.get("enriched_at"), field="enriched_at"
                    ),
                    "status": status,
                    "stale": stale,
                    "safe_error_code": safe_error_code,
                }
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            invalid += 1
    valid.sort(
        key=lambda row: (str(row["source"]), str(row["identifier"]))
    )
    return valid, invalid


def _scope_groups(
    facts: list[dict[str, Any]],
    *,
    source_status: Iterable[Mapping[str, Any]] = (),
) -> dict[tuple[str, str, str, str], list[dict[str, Any]]]:
    groups: dict[
        tuple[str, str, str, str], list[dict[str, Any]]
    ] = {}
    for fact in facts:
        tenant = str(fact["tenant_id"])
        subscription = str(fact["subscription_id"])
        connection = str(fact["connection_id"])
        for key in (
            ("tenant", tenant, "", ""),
            ("subscription", tenant, subscription, ""),
            ("connection", tenant, subscription, connection),
        ):
            groups.setdefault(key, []).append(fact)
    for row in source_status:
        tenant = str(row.get("tenant_id") or "").strip()
        subscription = str(row.get("subscription_id") or "").strip()
        connection = str(row.get("connection_id") or "").strip()
        if not tenant:
            continue
        groups.setdefault(("tenant", tenant, "", ""), [])
        if subscription:
            groups.setdefault(
                ("subscription", tenant, subscription, ""),
                [],
            )
        if subscription and connection:
            groups.setdefault(
                ("connection", tenant, subscription, connection),
                [],
            )
    return groups


def _latest_secure_scores(
    rows: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, str], tuple[float, float, str]]:
    latest: dict[tuple[str, str], tuple[float, float, str]] = {}
    for raw in rows:
        row = dict(raw)
        tenant = str(row.get("tenant_id") or "").casefold()
        subscription = str(
            row.get("subscription_id") or row.get("subscriptionId") or ""
        ).casefold()
        if not tenant or not subscription:
            continue
        payload = _json_mapping(row.get("payload_json"), default={})
        score = payload.get("score")
        if isinstance(payload.get("properties"), Mapping):
            score = payload["properties"].get("score", score)
        score = score if isinstance(score, Mapping) else {}
        current = row.get(
            "currentScore",
            row.get("current_score", score.get("current")),
        )
        maximum = row.get(
            "maxScore",
            row.get("max_score", score.get("max")),
        )
        try:
            current_value = float(current)
            maximum_value = float(maximum)
        except (TypeError, ValueError):
            continue
        if maximum_value <= 0 or current_value < 0:
            continue
        timestamp = str(
            row.get("observedAt")
            or row.get("timestamp")
            or row.get("observed_at")
            or ""
        )
        previous = latest.get((tenant, subscription))
        if previous is None or timestamp > previous[2]:
            latest[(tenant, subscription)] = (
                current_value,
                maximum_value,
                timestamp,
            )
    return latest


def _matching_source_status(
    rows: list[dict[str, Any]],
    *,
    tenant_id: str,
    subscription_id: str,
    connection_id: str,
    source_families: set[str],
) -> dict[str, Any]:
    normalized_families = {
        evidence_family(value) for value in source_families
    }
    scoped = [
        row
        for row in rows
        if str(row.get("tenant_id") or "").casefold()
        in {"", "system", tenant_id.casefold()}
        and str(row.get("subscription_id") or "").casefold()
        in {"", subscription_id.casefold()}
        and evidence_family(str(row.get("source_family") or ""))
        in normalized_families
    ]
    expected_connection = connection_id.casefold()
    matches = [
        row
        for row in scoped
        if str(row.get("connection_id") or "").casefold()
        == expected_connection
    ]
    if not matches:
        # Legacy publication status was subscription-scoped and used
        # ``default`` while immutable observations retained their synthesized
        # ``legacy:<subscription>`` or registered connection identity. Treat
        # only an explicit default/blank status as the subscription-wide
        # fallback; never borrow another named connection's status.
        matches = [
            row
            for row in scoped
            if str(row.get("connection_id") or "").casefold()
            in {"", "default"}
        ]
    if not matches:
        return {}
    latest_by_family: dict[str, dict[str, Any]] = {}
    for row in matches:
        family = str(row.get("source_family") or "").casefold()
        previous = latest_by_family.get(family)
        if previous is None or _source_status_timestamp(
            row
        ) > _source_status_timestamp(previous):
            latest_by_family[family] = row
    worst_rank = min(
        _source_status_rank(row) for row in latest_by_family.values()
    )
    return max(
        (
            row
            for row in latest_by_family.values()
            if _source_status_rank(row) == worst_rank
        ),
        key=_source_status_timestamp,
    )


def _source_status_timestamp(row: Mapping[str, Any]) -> str:
    return str(
        row.get("last_attempt_at")
        or row.get("attempted_at")
        or row.get("timestamp")
        or ""
    )


def _source_status_rank(row: Mapping[str, Any]) -> int:
    value = str(
        row.get("state")
        or row.get("status")
        or row.get("completeness")
        or ""
    ).casefold()
    if value in {
        "complete",
        "healthy",
        "healthy-empty",
        "success",
        "succeeded",
    }:
        return 2
    if value in {
        "degraded",
        "failed-with-lkg",
        "partial",
        "stale",
    }:
        return 1
    return 0


def _sla_fields(
    current: Mapping[str, Any],
    *,
    projected_at: str,
) -> dict[str, Any]:
    first_detected = current.get("first_detected_at")
    if (
        not first_detected
        or str(current.get("first_detection_quality") or "") != "provider"
    ):
        return {
            "sla_state": "indeterminate",
            "sla_age_seconds": None,
            "sla_target_seconds": None,
            "sla_due_at": None,
            "sla_overdue": None,
        }
    detected = _parsed_utc(first_detected, field="first_detected_at")
    projected = _parsed_utc(projected_at, field="projected_at")
    age = max(0, int((projected - detected).total_seconds()))
    target_value = current.get("sla_target_seconds")
    if target_value in (None, ""):
        return {
            "sla_state": str(current.get("sla_state") or "indeterminate"),
            "sla_age_seconds": age,
            "sla_target_seconds": None,
            "sla_due_at": None,
            "sla_overdue": None,
        }
    target = int(target_value)
    if target < 0:
        raise ValueError("sla_target_seconds cannot be negative")
    due = detected + timedelta(seconds=target)
    overdue = projected > due
    return {
        "sla_state": "overdue" if overdue else "within_sla",
        "sla_age_seconds": age,
        "sla_target_seconds": target,
        "sla_due_at": due.isoformat().replace("+00:00", "Z"),
        "sla_overdue": overdue,
    }


def _unique_exposure_rows(
    rows: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_exposure: dict[str, dict[str, Any]] = {}
    for row in rows:
        exposure_id = str(row["exposure_id"])
        previous = by_exposure.get(exposure_id)
        if previous is None:
            by_exposure[exposure_id] = row
            continue
        if int(row["represented_workload_count"]) > int(
            previous["represented_workload_count"]
        ):
            by_exposure[exposure_id] = row
    return [by_exposure[key] for key in sorted(by_exposure)]


def _base_row(
    identity: str,
    *,
    tenant_id: str,
    subscription_id: str,
    generation_id: str,
    projected_at: str,
) -> dict[str, Any]:
    return {
        "tenant_id": tenant_id,
        "subscription_id": subscription_id,
        "resource_id": identity,
        "timestamp": projected_at,
        "change_version": identity,
        "ingestion_run_id": generation_id,
    }


def _scope_key(
    tenant_id: str,
    *,
    subscription_id: str,
    connection_id: str,
) -> str:
    return _stable_id(
        "exposure-scope:v1",
        tenant_id,
        subscription_id,
        connection_id,
    )


def _stable_id(namespace: str, *values: object) -> str:
    material = [
        str(value or "").strip().casefold().rstrip("/")
        for value in values
    ]
    digest = hashlib.sha256(
        _canonical_json(material).encode("utf-8")
    ).hexdigest()
    return f"{namespace}:{digest}"


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def _json_mapping(
    value: object,
    *,
    default: Mapping[str, Any],
) -> dict[str, Any]:
    if value in (None, ""):
        return dict(default)
    parsed = json.loads(str(value)) if isinstance(value, str) else value
    if not isinstance(parsed, Mapping):
        raise TypeError("Expected a JSON object")
    return dict(parsed)


def _required_text(row: Mapping[str, Any], field: str) -> str:
    value = str(row.get(field) or "").strip()
    if not value:
        raise ValueError(f"Gold Exposure requires {field}")
    return value


def _safe_text(value: object) -> str:
    text = str(value or "").strip()
    if len(text) > 8192 or any(ord(char) < 32 for char in text):
        return ""
    return text


def _completeness_for_status(value: object) -> str:
    status = str(value or "").casefold()
    if status in {"complete", "healthy", "healthy-empty", "succeeded"}:
        return "complete"
    if status in {"failed-with-lkg", "partial", "stale"}:
        return "partial"
    return "unavailable" if status else "unknown"


def _detail_path(weakness_kind: str, weakness_id: str) -> str:
    collection = "kbs" if weakness_kind.casefold() == "kb" else "cves"
    return f"/exposure/{collection}/{quote(weakness_id, safe='')}"


def _parsed_utc(value: object, *, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed.astimezone(UTC)


def _utc_timestamp(value: object, *, field: str) -> str:
    return _parsed_utc(value, field=field).isoformat().replace("+00:00", "Z")


def _optional_timestamp(value: object, *, field: str) -> str | None:
    if value in (None, ""):
        return None
    return _utc_timestamp(value, field=field)


def _source_date_or_timestamp(value: object) -> str | None:
    if value in (None, ""):
        return None
    text = str(value)
    if len(text) == 10:
        datetime.fromisoformat(text)
        return text
    return _utc_timestamp(text, field="source_at")


def _event_for(
    status: str,
    *,
    source_family: str,
    operation_succeeded: object,
) -> tuple[str, bool | None]:
    succeeded = (
        operation_succeeded
        if isinstance(operation_succeeded, bool)
        else None
    )
    if status == "installation_failed":
        return "installed", False
    if status in {"installed"}:
        return "installed", True if succeeded is None else succeeded
    if status in {"resolved", "healthy", "not_applicable", "notapplicable"}:
        return "resolved", True if succeeded is None else succeeded
    if status in {"missing", "reintroduced", "unhealthy", "active"}:
        return ("reintroduced" if status == "reintroduced" else "missing"), succeeded
    if source_family.casefold().startswith("azure_update_manager_installation"):
        return "installed", False
    raise ValueError(f"Unsupported normalized Exposure status: {status or '<empty>'}")


def _identity_payload(row: Mapping[str, Any]) -> object:
    legacy = row.get("legacy_payload")
    payload = dict(legacy) if isinstance(legacy, Mapping) else dict(row)
    for field in (
        "change_version",
        "ingested_at",
        "ingestion_run_id",
        "published_at",
        "run_at",
        "source_generation",
        "source_sequence",
        "timestamp",
    ):
        payload.pop(field, None)
    return payload


__all__ = [
    "EXPOSURE_GOLD_TABLES",
    "GOLD_EXPOSURE_CONTRACT_VERSION",
    "GOLD_EXPOSURE_DIMENSIONS_TABLE",
    "GOLD_EXPOSURE_EVIDENCE_TABLE",
    "GOLD_EXPOSURE_FACETS_TABLE",
    "GOLD_EXPOSURE_FACTS_TABLE",
    "GOLD_EXPOSURE_SUMMARIES_TABLE",
    "ContainerExposureProjection",
    "ExposureGoldProjection",
    "ExposureTemporalProjection",
    "build_temporal_projection",
    "observation_from_normalized",
    "project_exposure_gold",
    "project_granular_container_exposure",
    "reconcile_exposure_gold",
    "validate_exposure_gold",
]
