"""Reconstruct candidate entity facts without trusting Data Agent prose."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from api.scope import Scope
from fabric_pipelines.gold_grounding_contract import (
    GoldGroundedCitation,
    GoldGroundedFinding,
)
from ontology_discovery.evidence_projection import _record_lifecycle
from ontology_discovery.gold_source_provenance import VerifiedGoldEntitySource
from ontology_discovery.maintenance_materialization import VerifiedProductSnapshot
from operations.orchestration_contract import MAX_RETAINED_CITATIONS
from operations.page_context import (
    MAX_SELECTED_RESOURCES,
    _canonical_resource_attributes,
    _canonical_resource_id,
)

_MAX_RESOURCE_ID_LENGTH = 2_048
_MAX_ENTITY_TEXT_LENGTH = 512


class GoldCandidateRejected(ValueError):
    """A complete candidate batch cannot be independently reconstructed."""


@dataclass(frozen=True, repr=False)
class ReconstructedGoldEntity:
    """Fields and ontology lifecycle copied from a pinned entity row."""

    resource_id: str
    entity_type: str
    name: str
    resource_type: str
    location: str
    ontology_active_from: datetime
    source_observed_at: datetime


@dataclass(frozen=True, repr=False)
class ReconstructedGoldCandidates:
    """Verified candidate rows, not display-admitted or audited evidence."""

    entities: tuple[ReconstructedGoldEntity, ...]
    publication_generation: str
    ingestion_generation: str
    receipt_digest: str


def _resource_id(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or not value.isprintable()
        or len(value) > _MAX_RESOURCE_ID_LENGTH
    ):
        raise GoldCandidateRejected("gold_candidate_identity_invalid")
    try:
        canonical = _canonical_resource_id(value)
    except ValueError:
        raise GoldCandidateRejected("gold_candidate_identity_invalid") from None
    parts = canonical[1:].split("/")
    provider_index = 4 if len(parts) > 2 and parts[2] == "resourcegroups" else 2
    if (
        len(parts) < provider_index + 4
        or parts[provider_index] != "providers"
    ):
        raise GoldCandidateRejected("gold_candidate_identity_invalid")
    resource_parts = parts[provider_index + 2 :]
    if len(resource_parts) % 2 or any(
        resource_parts[index] == "providers"
        and (
            index + 2 >= len(resource_parts)
            or resource_parts[index + 2] == "providers"
        )
        for index in range(2, len(resource_parts), 2)
    ):
        raise GoldCandidateRejected("gold_candidate_identity_invalid")
    return canonical


def _entity_text(value: object, *, required: bool) -> str:
    if (
        not isinstance(value, str)
        or len(value) > _MAX_ENTITY_TEXT_LENGTH
        or (value and not value.isprintable())
        or (required and not value.strip())
    ):
        raise GoldCandidateRejected("gold_candidate_row_invalid")
    return value


def _ontology_active_from(row: dict[str, Any], verified_at: datetime) -> datetime:
    value = row.get("valid_from")
    if (
        _record_lifecycle(row) != "active"
        or not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > 64
    ):
        raise GoldCandidateRejected("gold_candidate_lifecycle_unverified")
    try:
        active_from = datetime.fromisoformat(value)
        if (
            active_from.tzinfo is None
            or active_from.utcoffset() is None
            or active_from > verified_at
        ):
            raise ValueError
        return active_from.astimezone(UTC)
    except (OverflowError, ValueError):
        raise GoldCandidateRejected("gold_candidate_lifecycle_unverified") from None


def _source_identity(source: VerifiedGoldEntitySource) -> tuple[Any, ...]:
    if (
        type(source) is not VerifiedGoldEntitySource
        or type(source.snapshot) is not VerifiedProductSnapshot
        or source.snapshot.table != "ontology_entities"
        or any(
            not isinstance(value, str) or not value or value != value.strip()
            for value in (
                source.pointer_etag,
                source.source_generation,
                source.tenant_id,
                source.subscription_id,
                source.ingestion_generation,
            )
        )
        or any(
            not isinstance(value, datetime)
            or value.tzinfo is None
            or value.utcoffset() is None
            for value in (source.source_observed_at, source.verified_at)
        )
        or source.source_observed_at > source.verified_at
    ):
        raise GoldCandidateRejected("gold_candidate_source_invalid")
    return (
        source.snapshot,
        source.pointer_etag,
        source.source_generation,
        source.ingestion_generation,
        source.tenant_id,
        source.subscription_id,
        source.source_observed_at,
    )


def reconstruct_gold_entity_candidates(
    *,
    findings: list[GoldGroundedFinding] | tuple[GoldGroundedFinding, ...],
    authorized_resource_ids: set[str] | frozenset[str] | list[str] | tuple[str, ...],
    effective_scope: Scope,
    verify_source: Callable[[], VerifiedGoldEntitySource],
) -> ReconstructedGoldCandidates:
    """Rebuild a whole candidate batch from a reverified, pinned source.

    The resource allowlist and verifier must be server-owned. Only entity
    resource IDs are taken from the Data Agent; its prose, timestamps,
    confidence, and scope claims never become facts. Each pinned ontology row
    must have an active, non-retired lifecycle with a nonfuture start. This is
    an ontology-record observation, not proof of the resource's live lifecycle
    or existence. Resource ID validation is structural, not provider validation.
    Returned rows are not audited or approved for display or narration.
    Source reads are not a hard memory or deadline bound.
    """
    if type(effective_scope) is not Scope or not Scope.is_unrestricted(effective_scope):
        raise GoldCandidateRejected("gold_candidate_scope_unavailable")
    if (
        not isinstance(authorized_resource_ids, (set, frozenset, list, tuple))
        or not authorized_resource_ids
        or len(authorized_resource_ids) > MAX_SELECTED_RESOURCES
        or not isinstance(findings, (list, tuple))
        or not findings
        or len(findings) > MAX_SELECTED_RESOURCES
    ):
        raise GoldCandidateRejected("gold_candidate_batch_invalid")
    allowed = {_resource_id(value) for value in authorized_resource_ids}
    selected: set[str] = set()
    citation_count = 0
    for finding in findings:
        if (
            type(finding) is not GoldGroundedFinding
            or finding.degraded
            or not finding.scope_ok
            or not finding.resource_ids
            or len(finding.resource_ids) > MAX_SELECTED_RESOURCES
            or not finding.citations
        ):
            raise GoldCandidateRejected("gold_candidate_batch_invalid")
        citation_count += len(finding.citations)
        if citation_count > MAX_RETAINED_CITATIONS:
            raise GoldCandidateRejected("gold_candidate_batch_invalid")
        resources = [_resource_id(value) for value in finding.resource_ids]
        if len(set(resources)) != len(resources) or not set(resources) <= allowed:
            raise GoldCandidateRejected("gold_candidate_scope_conflict")
        cited: list[str] = []
        for citation in finding.citations:
            if (
                type(citation) is not GoldGroundedCitation
                or not isinstance(citation.gold_table, str)
                or len(citation.gold_table) > 128
                or citation.gold_table.strip().casefold() != "ontology_entities"
            ):
                raise GoldCandidateRejected("gold_candidate_table_unsupported")
            cited.append(_resource_id(citation.row_key))
        if len(set(cited)) != len(cited) or set(cited) != set(resources):
            raise GoldCandidateRejected("gold_candidate_citation_conflict")
        selected.update(resources)
    if len(selected) > MAX_SELECTED_RESOURCES:
        raise GoldCandidateRejected("gold_candidate_batch_invalid")

    source = verify_source()
    initial_identity = _source_identity(source)
    rows_by_id: dict[str, dict[str, Any]] = {}
    for row in source.snapshot.rows():
        if not isinstance(row, dict):
            raise GoldCandidateRejected("gold_candidate_source_invalid")
        try:
            resource_id = _resource_id(row.get("resource_id"))
        except GoldCandidateRejected:
            continue
        if resource_id not in selected:
            continue
        if resource_id in rows_by_id:
            raise GoldCandidateRejected("gold_candidate_row_ambiguous")
        rows_by_id[resource_id] = row
    if set(rows_by_id) != selected:
        raise GoldCandidateRejected("gold_candidate_row_missing")

    entities: list[ReconstructedGoldEntity] = []
    for resource_id in sorted(selected):
        row = rows_by_id[resource_id]
        tenant = row.get("tenant_id")
        subscription = row.get("subscription_id")
        if (
            not isinstance(tenant, str)
            or tenant.casefold() != source.tenant_id.casefold()
            or not isinstance(subscription, str)
            or subscription.casefold() != source.subscription_id.casefold()
            or _canonical_resource_attributes(resource_id)["subscription"]
            != source.subscription_id.casefold()
            or row.get("ingestion_run_id") != source.ingestion_generation
        ):
            raise GoldCandidateRejected("gold_candidate_source_conflict")
        entities.append(
            ReconstructedGoldEntity(
                resource_id=resource_id,
                entity_type=_entity_text(row.get("entity_type"), required=True),
                name=_entity_text(row.get("name"), required=True),
                resource_type=_entity_text(row.get("resource_type"), required=False),
                location=_entity_text(row.get("location"), required=False),
                ontology_active_from=_ontology_active_from(row, source.verified_at),
                source_observed_at=source.source_observed_at,
            )
        )

    current = verify_source()
    if (
        _source_identity(current) != initial_identity
        or current.verified_at < source.verified_at
    ):
        raise GoldCandidateRejected("gold_candidate_source_changed")
    return ReconstructedGoldCandidates(
        entities=tuple(entities),
        publication_generation=source.snapshot.generation_id,
        ingestion_generation=source.ingestion_generation,
        receipt_digest=source.snapshot.receipt_digest,
    )
