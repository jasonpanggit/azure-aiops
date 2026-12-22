"""Verify a connection-scoped slice of a published ontology against its source.

This is a shadow/qualification seam, not a production provider: it reads the
bound source generation to prove projection parity. It does not prove that the
normalised source files contain every row acquired from the upstream queries.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from ontology_discovery.gold_source_provenance import verify_gold_entity_source
from ontology_discovery.maintenance_materialization import (
    read_verified_staged_generation,
)
from ontology_discovery.publisher import PublicationSafetyError
from ontology_discovery.source_binding import (
    manifest_digest,
    source_root_digest,
    validate_source_binding,
)
from storage.bounded_reads import BoundedReadConflictError, BoundedReadUnsupportedError
from storage.datasets import DatasetStore

from .governance_snapshot import _unpack
from .scope import Scope, scope_attributes

_ENTITY_TYPE = re.compile(r"[A-Za-z][A-Za-z0-9_]*\Z")


@dataclass(frozen=True)
class PublishedDomainSlice:
    """A scoped slice whose source projection and product receipt were verified."""

    generation_id: str
    source_generation: str
    receipt_digest: str
    _rows_json: bytes = field(repr=False)

    def rows(self) -> list[dict[str, Any]]:
        """Return independent copies of the admitted ontology rows."""
        return json.loads(self._rows_json)


def read_verified_domain_slice(
    *,
    scope: Scope,
    entity_types: tuple[str, ...],
    **source_verification: Any,
) -> PublishedDomainSlice:
    """Check exact source-file projection parity before returning scoped rows.

    ``scope`` and all verifier configuration must be server-owned; this
    function does not authenticate a principal. Only one explicitly selected
    connection and subscription are supported. Missing scope attributes,
    ambiguous identities and projection differences fail closed.
    """
    connection_id = source_verification.get("connection_id")
    if (
        type(scope) is not Scope
        or not scope.is_satisfiable()
        or not isinstance(connection_id, str)
        or not connection_id.strip()
        or scope.values("subscription_connection") != {connection_id.strip().casefold()}
        or len(scope.values("subscription")) != 1
        or not isinstance(entity_types, tuple)
        or not entity_types
        or any(not isinstance(value, str) or not _ENTITY_TYPE.fullmatch(value) for value in entity_types)
        or len(set(entity_types)) != len(entity_types)
    ):
        raise PublicationSafetyError("domain_scope_or_configuration_invalid")

    proof = verify_gold_entity_source(**source_verification)
    if scope.values("subscription") != {proof.subscription_id.casefold()}:
        raise PublicationSafetyError("domain_scope_or_configuration_invalid")
    storage = source_verification["storage"]
    reader = source_verification["reader"]
    staged = read_verified_staged_generation(
        storage,
        proof.snapshot.generation_id,
        max_artifact_bytes=source_verification["max_staged_artifact_bytes"],
    )
    generation, receipt = reader.active(
        max_control_document_bytes=source_verification["max_control_document_bytes"],
        max_receipt_entries=source_verification["max_receipt_entries"],
    )
    manifest = staged["manifest"]
    if (
        generation != proof.snapshot.generation_id
        or receipt is None
        or receipt.get("receipt_digest") != proof.snapshot.receipt_digest
        or any(
            receipt.get(key) != manifest.get(key)
            for key in ("content_hash", "entity_hash", "relationship_hash")
        )
    ):
        raise PublicationSafetyError("domain_source_changed")
    try:
        binding = validate_source_binding(
            staged["lineage"].get("source_binding"),
            connection_id=connection_id,
            logical_source_generation=proof.source_generation,
        )
        root = source_verification["source_root"]
        if (
            source_root_digest(root) != binding["source_root_digest"]
            or binding["ingestion_generation"] != proof.ingestion_generation
            or binding["tenant_id"].casefold() != proof.tenant_id.casefold()
            or binding["subscription_id"].casefold() != proof.subscription_id.casefold()
        ):
            raise ValueError("source binding changed")
        names = {f"entities/{name}" for name in entity_types}
        source_manifest, datasets = DatasetStore(root).read_verified_generation(
            proof.ingestion_generation,
            required_datasets=names,
            max_total_bytes=source_verification["max_ingestion_generation_bytes"],
        )
        if manifest_digest(source_manifest) != binding["manifest_digest"]:
            raise ValueError("source manifest changed")
        admitted = _verify_projection(
            proof.snapshot.rows(),
            datasets,
            entity_types,
            scope,
            proof.tenant_id,
            proof.subscription_id,
        )
    except (
        BoundedReadConflictError,
        BoundedReadUnsupportedError,
        KeyError,
        OSError,
        TypeError,
        ValueError,
    ):
        raise PublicationSafetyError("domain_projection_unverified") from None

    latest = verify_gold_entity_source(**source_verification)
    if (
        latest.snapshot != proof.snapshot
        or latest.pointer_etag != proof.pointer_etag
        or latest.source_generation != proof.source_generation
        or latest.ingestion_generation != proof.ingestion_generation
        or latest.tenant_id != proof.tenant_id
        or latest.subscription_id != proof.subscription_id
        or latest.source_observed_at != proof.source_observed_at
        or latest.verified_at < proof.verified_at
    ):
        raise PublicationSafetyError("domain_source_changed")
    return PublishedDomainSlice(
        generation_id=proof.snapshot.generation_id,
        source_generation=proof.source_generation,
        receipt_digest=proof.snapshot.receipt_digest,
        _rows_json=json.dumps(admitted, sort_keys=True, separators=(",", ":")).encode(),
    )


def _verify_projection(
    published: list[dict[str, Any]],
    datasets: dict[str, list[dict[str, Any]]],
    entity_types: tuple[str, ...],
    scope: Scope,
    tenant_id: str,
    subscription_id: str,
) -> list[dict[str, Any]]:
    expected: dict[tuple[str, str], dict[str, Any]] = {}
    for kind in entity_types:
        rows = datasets[f"entities/{kind}"]
        if not rows:
            raise ValueError("empty source family has no projection completeness proof")
        for row in rows:
            identity = str(row.get("id") or row.get("sourceId") or "").casefold()
            key = (kind, identity)
            if not identity or key in expected:
                raise ValueError("ambiguous source identity")
            expected[key] = row

    actual: dict[tuple[str, str], dict[str, Any]] = {}
    for row in published:
        kind = row.get("entity_type")
        if kind not in entity_types:
            continue
        identity = str(row.get("resource_id") or "").casefold()
        key = (kind, identity)
        if not identity or key in actual:
            raise ValueError("ambiguous published identity")
        actual[key] = row
    if actual.keys() != expected.keys():
        raise ValueError("source and published membership differ")

    admitted = []
    for key, row in actual.items():
        payload = json.loads(row.get("payload_json", ""))
        source = expected[key]
        if (
            not isinstance(payload, dict)
            or json.dumps(payload, sort_keys=True) != json.dumps(source, sort_keys=True)
            or str(row.get("tenant_id") or "").casefold() != tenant_id.casefold()
            or str(row.get("subscription_id") or "").casefold()
            != subscription_id.casefold()
            or row.get("name")
            != (source.get("name") or source.get("displayName") or key[1].rsplit("/", 1)[-1])
            or row.get("resource_type") != str(source.get("resourceType") or "")
            or row.get("location") != str(source.get("location") or "")
            or row.get("timestamp")
            != (
                source.get("lastObservedTimestamp")
                or source.get("createdTimestamp")
                or "1970-01-01T00:00:00Z"
            )
            or row.get("lifecycle_status") != "active"
        ):
            raise ValueError("source and published payload or tenant differ")
        attributes = scope_attributes(_unpack(row))
        if any(not attributes.get(name) for name in scope.dimensions):
            raise ValueError("published scope attributes are missing")
        if (
            attributes["subscription"].casefold() != subscription_id.casefold()
            or attributes["subscription_connection"].casefold()
            not in scope.values("subscription_connection")
        ):
            raise ValueError("published connection scope differs")
        if scope.matches(attributes):
            admitted.append(row)
    if not admitted:
        raise ValueError("no scoped rows have a completeness proof")
    return admitted
