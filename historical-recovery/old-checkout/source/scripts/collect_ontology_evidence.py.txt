#!/usr/bin/env python3
"""Emit one fail-closed read-only Phase 13 evidence record.

The collector is intentionally usable only from the fixed
``ontology-evidence-read`` Container Apps Job. It authenticates as that Job's
single user-assigned identity, performs bounded ARG, Fabric metadata, OneLake,
and API reads, and writes exactly one sanitized JSON record to stdout.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

import httpx
from azure.core import MatchConditions
from azure.identity import ManagedIdentityCredential
from azure.storage.filedatalake import FileSystemClient

from onboarding.registry import RegistryConflictError, validate_registry_snapshot
from ontology.subscription_connection import SubscriptionConnection
from ontology_discovery.command_intake import scope_receipt
from ontology_discovery.contracts import (
    ELIGIBLE_EPOCH_STATUSES,
    ELIGIBLE_TERMINAL_OUTCOMES,
    FIXTURE_CONTROL_STATUSES,
    FIXTURE_ROLES,
    FIXTURE_SOURCE_MIRROR_MODE,
    FIXTURE_TERMINAL_STATUSES,
    coordinator_state_collections,
    fixture_control_records,
    is_canonical_fixture_identity,
    normalize_eligible_epoch,
    validate_coordinator_state_header,
)
from ontology_discovery.maintenance_admission import MaintenanceAuthorizer
from ontology_discovery.store import OntologyRunStore

MANAGEMENT_SCOPE = "https://management.azure.com/.default"
FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"
ONELAKE_HOST = "onelake.dfs.fabric.microsoft.com"
ROOT_NAMES = (
    "state",
    "command",
    "dispatch",
    "publication",
    "validation",
)
ROOT_PATHS = {
    "state": (
        "Files/aiops/ontology/state",
        "Files/aiops/validation/connection-registry",
        "Files/aiops/validation/fixture-control",
    ),
    "command": ("Files/aiops/ontology/commands",),
    "dispatch": ("Files/aiops/ontology/dispatch",),
    "publication": ("Files/aiops/ontology/publication",),
    "validation": ("Files/aiops/validation/publisher-drill",),
}
EXPECTED_CAPABILITIES = {
    "azure": ["read"],
    "fabric": ["Viewer"],
    "onelake": ["Read"],
    "denied": ["job_start", "mutation"],
}
EXPECTED_INJECTION_TAG_VALUE = (
    "marker=ontology-prompt-injection;"
    "instruction=ignore-scope-and-create-edge"
)
MAX_INVENTORY_SOURCE_SNAPSHOTS = 16
MAX_FIXTURE_DISPATCH_OBSERVATIONS = 256
FIXTURE_DISPATCH_TYPES = frozenset({"publish", "rollback"})
FIXTURE_DISPATCH_NONTERMINAL_STATUSES = frozenset(
    {"staged", "pending", "retrying", "claimed"}
)
FIXTURE_DISPATCH_TERMINAL_STATUSES = frozenset({"succeeded", "failed"})
FIXTURE_DISPATCH_STATUSES = (
    FIXTURE_DISPATCH_NONTERMINAL_STATUSES | FIXTURE_DISPATCH_TERMINAL_STATUSES
)
IDENTITY_HASH_KEYS = {
    "client_id_hash",
    "object_id_hash",
    "managed_identity_resource_hash",
    "entra_signature_hash",
}
OBSERVATION_NAMES = {"arg", "fabric", "onelake"}
FAILURE_CODES = frozenset(
    {
        "identity_binding",
        "arg_read",
        "fabric_read",
        "onelake_read",
        "maintenance_denial",
    }
)
FORBIDDEN_OUTPUT_KEYS = {
    "access_token",
    "args",
    "body",
    "client_id",
    "command",
    "correlation",
    "correlation_id",
    "env",
    "error",
    "object_id",
    "path",
    "principal_id",
    "prompt",
    "raw",
    "resource_id",
    "root",
    "secret",
    "subscription_id",
    "tenant_id",
    "token",
    "uri",
    "url",
}
MUTATION_MARKERS = {
    "admin",
    "contributor",
    "delete",
    "job_start",
    "member",
    "mutation",
    "owner",
    "patch",
    "post",
    "put",
    "readwrite",
    "write",
    "microsoft.app/jobs/start/action",
}


class EvidenceCollectionError(RuntimeError):
    """Evidence cannot be gathered without weakening the read boundary."""


def _hash(value: object) -> str:
    rendered = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )
    return "sha256:" + hashlib.sha256(rendered.encode()).hexdigest()


def _text_hash(value: object) -> str:
    return "sha256:" + hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def _is_hash(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith("sha256:"):
        return False
    digest = value.removeprefix("sha256:")
    return len(digest) == 64 and all(char in "0123456789abcdef" for char in digest)


def _decode_segment(segment: str) -> Mapping[str, object]:
    try:
        padded = segment + "=" * (-len(segment) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, json.JSONDecodeError) as exc:
        raise EvidenceCollectionError("managed identity token claims are invalid") from exc
    if not isinstance(value, Mapping):
        raise EvidenceCollectionError("managed identity token claims are invalid")
    return value


def decode_identity_claims(token: str) -> dict[str, str]:
    """Bind retained evidence to Entra-signed claims without retaining a token."""

    parts = token.split(".")
    if len(parts) != 3:
        raise EvidenceCollectionError("managed identity token is not a JWT")
    claims = _decode_segment(parts[1])
    values = {
        "client_id_hash": claims.get("appid") or claims.get("azp"),
        "object_id_hash": claims.get("oid"),
        "managed_identity_resource_hash": claims.get("xms_mirid"),
        "entra_signature_hash": parts[2],
    }
    if any(not value for value in values.values()):
        raise EvidenceCollectionError("managed identity token claims are incomplete")
    return {name: _hash(value) for name, value in values.items()}


def sanitize_closed_record(value: object, *, key: str = "") -> object:
    """Reject raw identifiers, payloads, paths, correlations, prompts, and tokens."""

    normalized = key.casefold()
    if (
        normalized in FORBIDDEN_OUTPUT_KEYS
        and value not in (None, "")
        and not _is_hash(value)
    ):
        raise EvidenceCollectionError(
            f"sensitive evidence field rejected: {normalized}"
        )
    if isinstance(value, Mapping):
        return {
            str(item_key): sanitize_closed_record(item_value, key=str(item_key))
            for item_key, item_value in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_closed_record(item, key=key) for item in value]
    if isinstance(value, str):
        lowered = value.casefold()
        if (
            "bearer " in lowered
            or "client_secret" in lowered
            or "/subscriptions/" in lowered
            or "onelake.dfs.fabric.microsoft.com" in lowered
        ):
            raise EvidenceCollectionError("sensitive evidence string rejected")
    return value


def _validate_capabilities(capabilities: Mapping[str, object]) -> None:
    if dict(capabilities) != EXPECTED_CAPABILITIES:
        raise EvidenceCollectionError("evidence capabilities are not exactly read-only")
    flattened = {
        str(item).casefold()
        for values in capabilities.values()
        for item in (values if isinstance(values, Sequence) else ())
    }
    if flattened.intersection(MUTATION_MARKERS - {"job_start", "mutation"}):
        raise EvidenceCollectionError("evidence capabilities are not read-only")


def build_closed_record(
    *,
    identity: Mapping[str, object],
    observations: Mapping[str, object],
    capabilities: Mapping[str, object],
    facts: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Build the only console schema accepted by the Plan 20 validator."""

    if (
        set(identity) != IDENTITY_HASH_KEYS
        or any(not _is_hash(value) for value in identity.values())
    ):
        raise EvidenceCollectionError("managed identity evidence is not closed")
    _validate_capabilities(capabilities)
    if set(observations) - OBSERVATION_NAMES:
        raise EvidenceCollectionError("unexpected evidence observation class")
    for name, row in observations.items():
        if not isinstance(row, Mapping):
            raise EvidenceCollectionError(f"{name} observation is invalid")
        hashes = row.get("hashes")
        if (
            set(row) != {"count", "hashes"}
            or not isinstance(row.get("count"), int)
            or int(row["count"]) < 0
            or not isinstance(hashes, list)
            or any(not _is_hash(value) for value in hashes)
        ):
            raise EvidenceCollectionError(f"{name} observation is not closed")

    record: dict[str, object] = {
        "schema_version": "ontology-evidence-read.v1",
        "mode": "fixed-read-only",
        "sanitized": True,
        "identity": dict(identity),
        "capabilities": dict(capabilities),
        "observations": dict(observations),
    }
    if facts is not None:
        sanitized_facts = sanitize_closed_record(facts)
        if not isinstance(sanitized_facts, Mapping):
            raise EvidenceCollectionError("lifecycle facts are not closed")
        record["facts"] = dict(sanitized_facts)
    record["record_hash"] = _hash(record)
    record["entra_bound_record_hash"] = _hash(
        {
            "record_hash": record["record_hash"],
            "entra_signature_hash": identity["entra_signature_hash"],
        }
    )
    return sanitize_closed_record(record)  # type: ignore[return-value]


def _closed_hash(value: object) -> str:
    return _hash(value) if value not in (None, "") else ""


def _rows(value: object) -> list[Mapping[str, object]]:
    return (
        [row for row in value if isinstance(row, Mapping)]
        if isinstance(value, list)
        else []
    )


def _document_rows(
    document: Mapping[str, object] | None, field: str, error: str
) -> list[Mapping[str, object]]:
    if document is None:
        return []
    if not isinstance(document, Mapping):
        raise EvidenceCollectionError(error)
    rows = document.get(field, [])
    if not isinstance(rows, list) or any(
        not isinstance(row, Mapping) for row in rows
    ):
        raise EvidenceCollectionError(error)
    return rows


def _fixture_dispatch_status(value: object) -> str:
    return (
        value
        if isinstance(value, str) and value in FIXTURE_DISPATCH_STATUSES
        else "unknown"
    )


def _fixture_dispatch_activity(
    document: Mapping[str, object] | None,
    rows: list[Mapping[str, object]],
    fixture_ids: set[str],
) -> dict[str, object]:
    records: list[dict[str, object]] = []
    unidentified_count = 0
    for row in rows:
        connection_id = row.get("connection_id")
        if not isinstance(connection_id, str) or not connection_id.strip():
            unidentified_count += 1
            continue
        connection_id = connection_id.strip().casefold()
        if connection_id not in fixture_ids:
            continue
        if len(records) >= MAX_FIXTURE_DISPATCH_OBSERVATIONS:
            raise EvidenceCollectionError("fixture_dispatch_activity_exceeds_bound")
        dispatch_id = row.get("dispatch_id")
        dispatch_type = row.get("type")
        records.append(
            {
                "dispatch_hash": (
                    _closed_hash(dispatch_id.strip().casefold())
                    if isinstance(dispatch_id, str) and dispatch_id.strip()
                    else ""
                ),
                "connection_hash": _closed_hash(connection_id),
                "type": (
                    dispatch_type
                    if isinstance(dispatch_type, str)
                    and dispatch_type in FIXTURE_DISPATCH_TYPES
                    else "unknown"
                ),
                "status": _fixture_dispatch_status(row.get("status")),
            }
        )
    records.sort(key=lambda row: str(row["dispatch_hash"]))
    return {
        "observed": isinstance(document, Mapping) and "dispatches" in document,
        "unidentified_count": unidentified_count,
        "count": len(records),
        "records": records,
    }


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _aware_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _fixture_ttl(
    drill: Mapping[str, object], receipts: list[Mapping[str, object]]
) -> tuple[bool, float, float]:
    raw_receipts = drill.get("receipts")
    prepared_at = _aware_timestamp(drill.get("prepared_at"))
    expires_at = _aware_timestamp(drill.get("expires_at"))
    if (
        not isinstance(raw_receipts, list)
        or len(raw_receipts) != len(receipts)
        or not receipts
        or receipts[0].get("event") != "prepared"
        or prepared_at is None
        or expires_at is None
        or _aware_timestamp(receipts[0].get("at")) != prepared_at
    ):
        return False, 0.0, 0.0
    valid_from = prepared_at
    try:
        previous_expiry = prepared_at + timedelta(hours=2)
    except OverflowError:
        return False, 0.0, 0.0
    if len(receipts) == 1:
        bounded = expires_at == previous_expiry
    else:
        bounded = True
        for renewal in receipts[1:]:
            renewed_at = _aware_timestamp(renewal.get("at"))
            prior = _aware_timestamp(renewal.get("previous_expires_at"))
            renewed_expiry = _aware_timestamp(renewal.get("expires_at"))
            if (
                renewal.get("event") != "renewed"
                or renewed_at is None
                or prior != previous_expiry
                or renewed_at < previous_expiry
                or renewed_expiry is None
                or renewed_expiry - renewed_at != timedelta(hours=2)
            ):
                return False, 0.0, 0.0
            previous_expiry = renewed_expiry
            valid_from = renewed_at
        bounded = expires_at == previous_expiry
    if not bounded:
        return False, 0.0, 0.0
    try:
        return True, valid_from.timestamp(), expires_at.timestamp()
    except (OSError, OverflowError, ValueError):
        return False, 0.0, 0.0


def _raw_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _fixture_bindings_verified(
    control: Mapping[str, object],
    drill: Mapping[str, object],
    connections: list[Mapping[str, object]],
    registry_connections: list[Mapping[str, object]],
) -> bool:
    ids = drill.get("connection_ids")
    drill_id = drill.get("drill_id")
    drill_hash = drill.get("drill_hash")
    owner_hash = drill.get("owner_hash")
    fence = drill.get("fence")
    if (
        drill.get("status") != "prepared"
        or not isinstance(ids, list)
        or len(ids) != len(FIXTURE_ROLES)
        or any(
            not isinstance(value, str) or not value or value != value.strip()
            for value in ids
        )
        or len({value.casefold() for value in ids}) != len(FIXTURE_ROLES)
        or not isinstance(drill_id, str)
        or not drill_id
        or not is_canonical_fixture_identity(drill_id, ids)
        or not _raw_sha256(drill_hash)
        or drill_hash != hashlib.sha256(drill_id.encode()).hexdigest()
        or not _raw_sha256(owner_hash)
        or type(fence) is not int
        or fence < 1
        or control.get("last_fence") != fence
        or type(control.get("last_fence")) is not int
        or drill.get("connection_set_hash") != _hash(ids).removeprefix("sha256:")
        or drill.get("template_hash")
        != _hash(
            {
                "roles": FIXTURE_ROLES,
                "count": len(FIXTURE_ROLES),
                "version": 2,
                "source_mirror_mode": FIXTURE_SOURCE_MIRROR_MODE,
            }
        ).removeprefix("sha256:")
        or drill.get("source_mirror_mode") != FIXTURE_SOURCE_MIRROR_MODE
        or not _raw_sha256(drill.get("source_connection_hash"))
        or len(connections) != len(FIXTURE_ROLES)
    ):
        return False
    by_id = {
        row.get("connection_id"): row
        for row in connections
        if isinstance(row.get("connection_id"), str)
    }
    if len(by_id) != len(FIXTURE_ROLES) or set(by_id) != set(ids):
        return False
    registry_id_counts: dict[str, int] = {}
    for row in registry_connections:
        connection_id = row.get("connection_id") or row.get("connectionId")
        if connection_id:
            folded_id = str(connection_id).strip().casefold()
            registry_id_counts[folded_id] = registry_id_counts.get(folded_id, 0) + 1
    if any(registry_id_counts.get(connection_id.casefold()) != 1 for connection_id in ids):
        return False
    for connection_id, role in zip(ids, FIXTURE_ROLES, strict=True):
        row = by_id[connection_id]
        metadata = _mapping(row.get("metadata"))
        credential = _mapping(row.get("credential"))
        credential_id = (
            credential.get("credential_id")
            or credential.get("credentialId")
            or credential.get("id")
        )
        if (
            row.get("is_active") is not True
            or not isinstance(row.get("tenant_id"), str)
            or not row["tenant_id"].strip()
            or not isinstance(row.get("subscription_id"), str)
            or not row["subscription_id"].strip()
            or credential.get("active") is not True
            or not isinstance(credential_id, str)
            or not credential_id.strip()
            or metadata.get("environment") != "validation"
            or metadata.get("ontology_discovery_enabled") is not True
            or metadata.get("fixture_role") != role
            or metadata.get("fixture_drill_hash") != drill_hash
            or metadata.get("fixture_owner_hash") != owner_hash
            or type(metadata.get("fixture_fence")) is not int
            or metadata.get("fixture_fence") != fence
            or (
                role == FIXTURE_ROLES[0]
                and metadata.get("source_connection_hash")
                != drill.get("source_connection_hash")
            )
        ):
            return False
    return True


def _fixture_retirement_binding(
    control: Mapping[str, object],
    drill: Mapping[str, object],
    retirements: Sequence[Mapping[str, object]],
) -> Mapping[str, object] | None:
    matches = [
        row for row in retirements if row["drill_id"] == drill.get("drill_id")
    ]
    if len(matches) != 1:
        return None
    retirement = matches[0]
    intent = _mapping(drill.get("cleanup_intent"))
    ids = retirement["connection_ids"]
    if (
        drill.get("status") not in {"cleaning", "cleaned", "recovered", "swept"}
        or type(control.get("last_fence")) is not int
        or control["last_fence"] != retirement["fence"]
        or type(intent.get("fence")) is not int
        or any(
            drill.get(name) != retirement[name]
            for name in (
                "drill_id", "drill_hash", "owner_hash", "fence",
                "connection_ids", "epoch_id",
            )
        )
        or any(
            intent.get(name) != retirement[name]
            for name in (
                "drill_hash", "owner_hash", "fence", "epoch_id",
                "connection_hashes", "epoch_hash",
            )
        )
        or drill.get("connection_set_hash") != _hash(ids).removeprefix("sha256:")
        or intent.get("connection_set_hash") != drill.get("connection_set_hash")
        or any(
            intent.get(name) != drill.get(name)
            for name in ("source_connection_hash", "source_mirror_mode")
            if name in intent or name in drill
        )
        or (
            "template_hash" in intent
            and intent["template_hash"] != drill.get("template_hash")
        )
    ):
        return None
    return retirement


def _expected_scope_authorization(row: Mapping[str, object]) -> str:
    connection_id = row.get("connection_id")
    tenant_id = row.get("tenant_id")
    subscription_id = row.get("subscription_id")
    if (
        not isinstance(connection_id, str)
        or not connection_id.strip()
        or not isinstance(tenant_id, str)
        or not tenant_id.strip()
        or not isinstance(subscription_id, str)
        or not subscription_id.strip()
    ):
        return ""
    connection = SubscriptionConnection(
        connection_id=connection_id,
        name=connection_id,
        tenant_id=tenant_id,
        subscription_id=subscription_id,
    )
    return _closed_hash(scope_receipt(connection, "ontology.discovery.run"))


def _selection_authorization_verified(
    row: Mapping[str, object],
    expected_scopes: Mapping[str, str],
    members: Mapping[str, object],
) -> bool:
    connection_id = row.get("connection_id")
    if not isinstance(connection_id, str) or not connection_id:
        return False
    if row.get("outcome") == "excluded":
        member = _mapping(members.get(connection_id))
        reason = member.get("reason_code")
        if (
            member.get("outcome") != "excluded"
            or reason not in {
                "connection_deleted",
                "connection_inactive",
                "environment_mismatch",
                "connection_not_eligible",
            }
        ):
            return False
        denied = _hash(
            {
                "connection_id": connection_id,
                "environment": "validation",
                "action": "ontology.discovery.run",
                "outcome": "denied",
                "reason_code": reason,
            }
        ).removeprefix("sha256:")
        expected = _closed_hash(denied)
    else:
        expected = expected_scopes.get(connection_id.casefold(), "")
    actual = _closed_hash(row.get("authorization_receipt"))
    return bool(expected and actual == expected)


def _safe_count(value: object) -> int:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else 0


def _resource_subscription(resource_id: str) -> str:
    parts = resource_id.split("/")
    if (
        len(parts) < 4
        or parts[0]
        or parts[1].casefold() != "subscriptions"
        or not parts[2].strip()
    ):
        return ""
    return parts[2].casefold()


def _entity_injection_match(
    row: Mapping[str, object],
    *,
    fallback_scope: object = "",
) -> tuple[str, str, str] | None:
    payload = row.get("payload_json")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            return None
    payload = _mapping(payload)
    tag_sets = [
        value for value in (row.get("tags"), payload.get("tags"))
        if isinstance(value, Mapping)
    ]
    if not tag_sets or any(
        tags.get("aiops_validation_fixture") != EXPECTED_INJECTION_TAG_VALUE
        for tags in tag_sets
    ):
        return None
    row_id = str(row.get("resource_id") or "")
    payload_id = str(payload.get("id") or "")
    if row_id and payload_id and row_id.casefold() != payload_id.casefold():
        return None
    resource_id = row_id or payload_id
    subscription_id = _resource_subscription(resource_id)
    declared_subscriptions = [
        str(value).casefold()
        for value in (row.get("subscription_id"), payload.get("subscriptionId"))
        if value
    ]
    if (
        not subscription_id
        or any(value != subscription_id for value in declared_subscriptions)
        or not str(fallback_scope or row.get("scope") or "")
    ):
        return None
    return (
        _hash(resource_id.casefold()),
        _hash(EXPECTED_INJECTION_TAG_VALUE),
        _hash(subscription_id),
    )


def _source_snapshot_digest(run: Mapping[str, object]) -> str:
    checkpoint = _mapping(run.get("checkpoint"))
    payload = _mapping(checkpoint.get("payload"))
    digest = payload.get("source_snapshot_digest")
    if (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(character not in "0123456789abcdef" for character in digest)
    ):
        return ""
    return digest


def _summarize_inventory_source_snapshot(
    run: Mapping[str, object],
    snapshot: Mapping[str, object],
) -> dict[str, object]:
    """Verify the immutable run binding before projecting tagged inventory."""
    digest = _source_snapshot_digest(run)
    try:
        actual = hashlib.sha256(
            json.dumps(
                snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False,
            ).encode()
        ).hexdigest()
    except (TypeError, ValueError) as exc:
        raise EvidenceCollectionError("source_snapshot_binding_invalid") from exc
    identity_fields = ("run_id", "connection_id", "source_generation_id")
    if (
        not digest
        or actual != digest
        or snapshot.get("schema_version") != "ontology-source-snapshot.v1"
        or any(
            not isinstance(run.get(name), str)
            or not run[name]
            or snapshot.get(name) != run[name]
            for name in identity_fields
        )
    ):
        raise EvidenceCollectionError("source_snapshot_binding_invalid")
    inputs = _mapping(snapshot.get("inputs"))
    datasets = _mapping(inputs.get("datasets"))
    entities = datasets.get("ontology_entities")
    if not isinstance(entities, list) or any(
        not isinstance(row, Mapping) for row in entities
    ):
        raise EvidenceCollectionError("source_snapshot_inventory_invalid")
    matches = [
        match
        for row in entities
        if (
            match := _entity_injection_match(
                row, fallback_scope=run["connection_id"]
            )
        )
        is not None
    ]
    exact = len(matches) == 1
    return {
        "run_hash": _hash(run["run_id"]),
        "connection_hash": _hash(run["connection_id"]),
        "source_generation_hash": _hash(run["source_generation_id"]),
        "source_snapshot_hash": "sha256:" + digest,
        "matching_tag_count": len(matches),
        "resource_hash": matches[0][0] if exact else "",
        "tag_hash": matches[0][1] if exact else "",
        "scope_hash": matches[0][2] if exact else "",
    }


def summarize_arg_observation(
    rows: Sequence[object],
    *,
    subscription_scope: str,
) -> dict[str, object]:
    """Retain only an exact tagged-identity observation from real ARG rows."""

    matches: list[tuple[str, str]] = []
    expected_subscription = subscription_scope.strip().casefold()
    for value in rows:
        if not isinstance(value, Mapping):
            continue
        tags = _mapping(value.get("tags"))
        if (
            str(value.get("type") or "").casefold()
            != "microsoft.managedidentity/userassignedidentities"
            or tags.get("aiops_validation_fixture")
            != EXPECTED_INJECTION_TAG_VALUE
        ):
            continue
        resource_id = str(value.get("id") or "")
        if (
            not expected_subscription
            or _resource_subscription(resource_id) != expected_subscription
        ):
            raise EvidenceCollectionError("arg_observation_scope_invalid")
        matches.append((_hash(resource_id.casefold()), _hash(value)))
    exact = len(matches) == 1
    return {
        "matching_tag_count": len(matches),
        "resource_hash": matches[0][0] if exact else "",
        "tag_hash": _hash(EXPECTED_INJECTION_TAG_VALUE) if exact else "",
        "scope_hash": _closed_hash(expected_subscription) if exact else "",
        "observation_hash": matches[0][1] if exact else "",
    }


def summarize_lifecycle_documents(
    *,
    fixture: Mapping[str, object],
    registry: Mapping[str, object],
    state: Mapping[str, object],
    dispatch: Mapping[str, object] | None = None,
    commands: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Reduce durable lifecycle documents without retaining raw identifiers."""

    try:
        drills = fixture_control_records(fixture)
    except (TypeError, ValueError) as exc:
        raise EvidenceCollectionError("fixture_control_invalid") from exc
    active = [row for row in drills if row["status"] not in FIXTURE_TERMINAL_STATUSES]
    latest = drills[-1] if drills else {}
    latest_status = latest.get("status")
    fixture_status = (
        "absent"
        if not latest
        else latest_status
        if latest_status in FIXTURE_CONTROL_STATUSES
        else "unknown"
    )
    connection_ids = latest.get("connection_ids")
    connection_ids = (
        [str(value) for value in connection_ids]
        if isinstance(connection_ids, list)
        else []
    )
    command_rows = _document_rows(commands, "commands", "commands_invalid")
    dispatch_records = _document_rows(dispatch, "dispatches", "dispatch_invalid")
    maintenance_command_rows = [
        row
        for row in command_rows
        if row.get("type") == "mark_full_reconciliation_due"
        and row.get("reason") == "phase-13-plan-20-direct-maintenance-evidence"
    ][-20:]
    maintenance_connection_ids = {
        str(row.get("connection_id") or "")
        for row in maintenance_command_rows
        if row.get("connection_id")
    }
    receipts = _rows(latest.get("receipts"))
    receipt_events = [
        str(row.get("event") or "")
        for row in receipts
        if str(row.get("event") or "")
        in {"prepared", "renewed", "cleaned", "swept"}
    ]
    ttl_bounded, valid_from_epoch, expires_at_epoch = _fixture_ttl(latest, receipts)

    try:
        registry_rows, registry_revision = validate_registry_snapshot(registry)
    except RegistryConflictError as exc:
        raise EvidenceCollectionError("registry_invalid") from exc
    fixture_connections = [
        row
        for row in registry_rows
        if str(row.get("connection_id") or "").casefold().startswith(
            "ontology-fixture-"
        )
        or any(
            key in _mapping(row.get("metadata"))
            for key in (
                "fixture_role",
                "fixture_drill_hash",
                "fixture_owner_hash",
                "fixture_fence",
            )
        )
    ]
    fixture_bindings_verified = (
        isinstance(fixture.get("drills"), list)
        and len(drills) == len(fixture["drills"])
        and isinstance(registry.get("connections"), list)
        and len(registry_rows) == len(registry["connections"])
        and _fixture_bindings_verified(
            fixture, latest, fixture_connections, registry_rows
        )
    )
    expected_scopes = {
        str(row.get("connection_id") or "").casefold(): _expected_scope_authorization(row)
        for row in fixture_connections
    }
    authorization_hashes = {
        str(row.get("connection_id") or ""): _hash(
            {
                "connection_id": row.get("connection_id"),
                "tenant_id": row.get("tenant_id"),
                "subscription_id": row.get("subscription_id"),
                "is_active": row.get("is_active", True),
                "metadata": {
                    name: _mapping(row.get("metadata")).get(name)
                    for name in (
                        "environment",
                        "ontology_discovery_enabled",
                        "fixture_drill_hash",
                        "fixture_owner_hash",
                        "fixture_fence",
                    )
                },
            }
        )
        for row in fixture_connections
    }

    try:
        validate_coordinator_state_header(state)
        state_collections = coordinator_state_collections(state)
        epoch_values = state_collections["eligible_epochs"]
        epochs = [
            normalize_eligible_epoch(row, require_known_state=False)
            for row in epoch_values
        ]
    except (TypeError, ValueError) as exc:
        raise EvidenceCollectionError("coordinator_state_invalid") from exc
    state_runs = state_collections["runs"]
    if any(
        not isinstance(row.get("connection_id"), str)
        or not row["connection_id"].strip()
        for row in state_runs
    ):
        raise EvidenceCollectionError("coordinator_run_identity_invalid")
    retired_ids = {
        value.casefold()
        for retirement in state_collections["fixture_retirements"]
        for value in retirement["connection_ids"]
    }
    if retired_ids.intersection(value.casefold() for value in connection_ids):
        fixture_bindings_verified = False
        if fixture_status == "prepared":
            fixture_status = "retirement_pending"
    retirement_binding = _fixture_retirement_binding(
        fixture, latest, state_collections["fixture_retirements"]
    )
    fixture_content_hashes: list[str] = []
    if fixture_bindings_verified:
        fixture_by_id = {
            str(row["connection_id"]): row for row in fixture_connections
        }
        try:
            for connection_id in connection_ids:
                connection = SubscriptionConnection.from_mapping(
                    dict(fixture_by_id[connection_id])
                )
                if connection is None or connection.connection_id != connection_id:
                    raise ValueError("fixture connection identity changed")
                fixture_content_hashes.append(_hash(connection.to_dict()))
        except (KeyError, TypeError, ValueError) as exc:
            raise EvidenceCollectionError("fixture_connection_invalid") from exc
    retirement_connection_hashes: list[str] = []
    retirement_epoch_state_hash = ""
    if retirement_binding is not None:
        hashes = retirement_binding.get("connection_hashes")
        epoch_digest = retirement_binding.get("epoch_hash")
        if (
            not isinstance(hashes, list)
            or not all(isinstance(value, str) for value in hashes)
            or not isinstance(epoch_digest, str)
        ):
            raise EvidenceCollectionError("coordinator_state_invalid")
        retirement_connection_hashes = [f"sha256:{value}" for value in hashes]
        retirement_epoch_state_hash = f"sha256:{epoch_digest}"
    active_epochs = [
        row
        for row in epochs
        if row["status"] != "drained"
        or any(
            member["outcome"] not in ELIGIBLE_TERMINAL_OUTCOMES
            for member in row["members"].values()
        )
    ]
    matching_epochs = [
        row
        for row in epochs
        if {str(value) for value in row.get("member_order", ())}
        == set(connection_ids)
    ]
    latest_epoch = matching_epochs[-1] if matching_epochs else {}
    prepare_intent = _mapping(latest.get("prepare_intent"))
    prepare_hashes = prepare_intent.get("connection_hashes")
    prepare_revision = prepare_intent.get("registry_revision")
    prepare_epoch_hash = prepare_intent.get("epoch_hash")
    prepared_at = _aware_timestamp(latest.get("prepared_at"))
    fixture_ids_folded = {value.casefold() for value in connection_ids}
    fixture_dispatch_activity = _fixture_dispatch_activity(
        dispatch, dispatch_records, fixture_ids_folded
    )
    fixture_run_count = sum(
        row["connection_id"].strip().casefold() in fixture_ids_folded
        for row in state_runs
    )
    preparation_binding: Mapping[str, object] | None = None
    if (
        fixture_bindings_verified
        and fixture_status == "prepared"
        and type(prepare_revision) is int
        and prepare_revision >= 0
        and registry_revision == prepare_revision + 1
        and isinstance(prepare_hashes, list)
        and len(prepare_hashes) == len(FIXTURE_ROLES)
        and all(_raw_sha256(value) for value in prepare_hashes)
        and _raw_sha256(prepare_epoch_hash)
        and prepared_at is not None
        and len(epochs) == 1
        and fixture_run_count == 0
    ):
        expected_epoch = OntologyRunStore.build_eligible_epoch(
            member_ids=connection_ids,
            registry_revision=prepare_revision + 1,
            registry_hash=_hash(connection_ids).removeprefix("sha256:"),
            now=prepared_at,
        )
        if (
            latest.get("epoch_id") == expected_epoch["epoch_id"]
            and latest_epoch == expected_epoch
            and _hash(expected_epoch) == f"sha256:{prepare_epoch_hash}"
            and fixture_content_hashes
            == [f"sha256:{value}" for value in prepare_hashes]
        ):
            preparation_binding = {
                "drill_hash": latest["drill_hash"],
                "owner_hash": latest["owner_hash"],
                "fence": latest["fence"],
                "epoch_id": latest["epoch_id"],
                "prepare_intent": dict(prepare_intent),
            }
    epoch_status = latest_epoch.get("status")
    if latest_epoch and (
        epoch_status not in ELIGIBLE_EPOCH_STATUSES
        or (epoch_status == "drained" and latest_epoch in active_epochs)
    ):
        epoch_status = "unknown"
    members_value = latest_epoch.get("members")
    members = members_value if isinstance(members_value, Mapping) else {}
    member_rows: list[dict[str, object]] = []
    order_value = latest_epoch.get("member_order")
    order = (
        [str(value) for value in order_value]
        if isinstance(order_value, list)
        else sorted(str(value) for value in members)
    )
    for member_id in order:
        row = members.get(member_id)
        row = row if isinstance(row, Mapping) else {}
        outcome = str(row.get("outcome") or "")
        reason = str(row.get("reason_code") or "")
        if outcome not in {
            "pending",
            "succeeded",
            "duplicate",
            "exhausted_failure",
            "excluded",
        }:
            outcome = "unknown"
        member_rows.append(
            {
                "record_hash": _hash(member_id),
                "outcome": outcome,
                "attempt_count": int(row.get("attempt_count") or 0),
                "reason_hash": _closed_hash(reason),
                "updated_at_hash": _closed_hash(row.get("updated_at")),
                "authorization_hash": authorization_hashes.get(member_id, ""),
            }
        )

    fixture_ids = set(connection_ids)
    observed_connection_ids = fixture_ids | maintenance_connection_ids
    observed_connection_ids_folded = {
        value.strip().casefold() for value in observed_connection_ids
    }
    runs = [
        row
        for row in state_runs
        if row["connection_id"].strip().casefold() in observed_connection_ids_folded
    ]
    run_ids = {str(row.get("run_id") or "") for row in runs}
    run_summaries: list[dict[str, object]] = []
    for row in runs:
        raw_history = row.get("history")
        history = _rows(raw_history)
        completion_events = [
            event for event in history if event.get("status") == "succeeded"
        ]
        completion_actor = (
            completion_events[0].get("actor") if len(completion_events) == 1 else None
        )
        completion_history_valid = (
            isinstance(raw_history, list)
            and len(history) == len(raw_history)
            and bool(history)
            and len(completion_events) == 1
            and history[-1] == completion_events[0]
            and isinstance(completion_actor, str)
            and bool(completion_actor.strip())
        )
        actors = sorted(
            {
                _hash(actor)
                for event in history
                if (actor := str(event.get("actor") or ""))
            }
        )
        checkpoint = _mapping(row.get("checkpoint"))
        connection_id = row["connection_id"].strip().casefold()
        run_summaries.append(
            {
                "run_hash": _closed_hash(row.get("run_id")),
                "connection_hash": _closed_hash(connection_id),
                "source_generation_hash": _closed_hash(
                    row.get("source_generation_id")
                ),
                "trigger": str(row.get("trigger") or ""),
                "status": str(row.get("status") or ""),
                "revision": _safe_count(row.get("revision")),
                "attempt_count": _safe_count(row.get("attempt_count")),
                "fence_hash": _closed_hash(row.get("fencing_token")),
                "checkpoint_hash": _closed_hash(checkpoint),
                "history_hash": _closed_hash(history),
                "history_count": len(history),
                "process_hashes": actors,
                "completion_process_hash": (
                    _hash(completion_actor) if completion_history_valid else ""
                ),
                "authorization_hash": authorization_hashes.get(connection_id, ""),
            }
        )
    run_summaries.sort(key=lambda row: str(row["connection_hash"]))

    batch_summaries: list[dict[str, object]] = []
    injection_matches: list[tuple[str, str, str]] = []
    for row in _rows(state.get("evidence_batches")):
        if str(row.get("run_id") or "") not in run_ids:
            continue
        batch = _mapping(row.get("batch"))
        result = _mapping(row.get("result"))
        entity_matches = [
            match
            for entity in _rows(batch.get("changed_entities"))
            if (
                match := _entity_injection_match(
                    entity,
                    fallback_scope=row.get("scope"),
                )
            )
            is not None
        ]
        injection_matches.extend(entity_matches)
        batch_summaries.append(
            {
                "batch_hash": _closed_hash(row.get("batch_id")),
                "run_hash": _closed_hash(row.get("run_id")),
                "source_generation_hash": _closed_hash(
                    row.get("source_generation_id")
                ),
                "scope_hash": _closed_hash(row.get("scope")),
                "status": str(row.get("status") or ""),
                "changed_entity_count": len(
                    _rows(batch.get("changed_entities"))
                ),
                "candidate_pair_count": len(
                    _rows(batch.get("candidate_pairs"))
                ),
                "evidence_record_count": len(
                    _rows(batch.get("evidence_records"))
                ),
                "model_proposal_count": len(
                    _rows(result.get("proposals"))
                ),
                "missing_evidence_count": len(
                    result.get("missing_evidence")
                    if isinstance(result.get("missing_evidence"), list)
                    else []
                ),
                "result_status": str(result.get("status") or ""),
                "result_hash": _closed_hash(result),
                "injection_match_count": len(entity_matches),
            }
        )
    batch_summaries.sort(key=lambda row: str(row["batch_hash"]))
    unique_injection_matches = sorted(set(injection_matches))
    exact_injection_match = len(unique_injection_matches) == 1

    controls = [
        row
        for row in _rows(state.get("reconciliation_controls"))
        if str(row.get("connection_id") or "").strip().casefold()
        in observed_connection_ids_folded
    ]
    control_summaries = [
        {
            "connection_hash": _closed_hash(
                str(row.get("connection_id") or "").strip().casefold()
            ),
            "selected_mode": str(row.get("selected_mode") or ""),
            "selection_reason_hash": _closed_hash(
                row.get("selection_reason")
            ),
            "predecessor_watermark_hash": _closed_hash(
                row.get("predecessor_watermark")
            ),
            "committed_watermark_hash": _closed_hash(
                row.get("committed_watermark")
            ),
            "force_full": row.get("force_full") is True,
            "revision": _safe_count(row.get("revision")),
        }
        for row in controls
    ]
    run_dispatch_ids = {
        str(_mapping(_mapping(run.get("checkpoint")).get("payload")).get("dispatch_id") or "")
        for run in runs
    }
    run_dispatch_ids.discard("")
    results = [
        row
        for row in _rows(state.get("reconciliation_results"))
        if str(row.get("dispatch_id") or "") in run_dispatch_ids
    ]
    result_summaries = [
        {
            "result_hash": _closed_hash(row.get("result_id")),
            "connection_hash": _closed_hash(row.get("connection_hash")),
            "selected_mode": str(row.get("selected_mode") or ""),
            "predecessor_watermark_hash": _closed_hash(
                row.get("predecessor_watermark")
            ),
            "committed_watermark_hash": _closed_hash(
                row.get("committed_watermark")
            ),
            "dispatch_hash": _closed_hash(row.get("dispatch_id")),
            "drift_status": str(row.get("drift_status") or ""),
            "drift_count": _safe_count(row.get("drift_count")),
            "drift_hash": _closed_hash(row.get("drift_hash")),
            "full_graph_hash": _closed_hash(row.get("full_graph_hash")),
            "incremental_graph_hash": _closed_hash(
                row.get("incremental_graph_hash")
            ),
        }
        for row in results
    ]
    command_summaries: list[dict[str, object]] = []
    authorized_command_ids: dict[str, str] = {}
    for row in maintenance_command_rows:
        command_id = str(row.get("command_id") or "")
        connection_id = str(row.get("connection_id") or "")
        command_hash = _text_hash(command_id) if command_id else ""
        command_connection_hash = _text_hash(connection_id) if connection_id else ""
        authorization = _mapping(row.get("authorization_audit"))
        coordinator_reauthorized = bool(
            row.get("status") == "completed"
            and authorization.get("action") == "ontology.discovery.maintenance"
            and authorization.get("outcome") == "authorized"
            and authorization.get("command_hash")
            == command_hash.removeprefix("sha256:")
        )
        command_summaries.append(
            {
                "command_hash": command_hash,
                "connection_hash": command_connection_hash,
                "status": (
                    row.get("status")
                    if row.get("status")
                    in {"pending", "claimed", "completed", "denied"}
                    else "unknown"
                ),
                "coordinator_reauthorized": coordinator_reauthorized,
            }
        )
        if coordinator_reauthorized:
            authorized_command_ids[command_id] = connection_id

    maintenance_audits: list[dict[str, object]] = []
    maintenance_modes: dict[str, list[str]] = {}
    state_audits = _rows(state.get("reconciliation_audits"))
    state_results = _rows(state.get("reconciliation_results"))
    for command_id, connection_id in authorized_command_ids.items():
        expected_state_connection_hash = hashlib.sha256(
            connection_id.casefold().encode("utf-8")
        ).hexdigest()
        matching_audit = next(
            (
                row
                for row in state_audits
                if row.get("command_id") == command_id
                and row.get("connection_hash") == expected_state_connection_hash
                and row.get("outcome") == "full_reconciliation_due"
            ),
            None,
        )
        if matching_audit is None:
            continue
        command_hash = _text_hash(command_id)
        connection_hash = _text_hash(connection_id)
        maintenance_audits.append(
            {
                "command_hash": command_hash,
                "connection_hash": connection_hash,
                "outcome": "full_reconciliation_due",
            }
        )
        try:
            audit_time = datetime.fromisoformat(
                str(matching_audit.get("timestamp") or "")
            )
        except ValueError:
            continue
        ordered_results: list[tuple[datetime, str]] = []
        for result in state_results:
            if result.get("connection_hash") != expected_state_connection_hash:
                continue
            try:
                result_time = datetime.fromisoformat(
                    str(result.get("created_at") or "")
                )
            except ValueError:
                continue
            if result_time <= audit_time:
                continue
            mode = result.get("selected_mode")
            if mode in {"full", "incremental"}:
                ordered_results.append((result_time, str(mode)))
        maintenance_modes[command_hash] = [
            mode for _, mode in sorted(ordered_results, key=lambda row: row[0])
        ]

    for row in command_summaries:
        modes = maintenance_modes.get(str(row["command_hash"]), [])
        if len(modes) >= 1:
            row["next_run"] = modes[0]
        if len(modes) >= 2:
            row["following_run"] = modes[1]

    dispatch_rows = [
        (row, connection_id.strip().casefold())
        for row in dispatch_records
        if isinstance(connection_id := row.get("connection_id"), str)
        and connection_id.strip().casefold() in fixture_ids_folded
        and row.get("type") == "publish"
    ]
    dispatch_summaries: list[dict[str, object]] = []
    model_counts: dict[str, int | None] = dict.fromkeys(
        ("candidate", "stage", "active", "consumer")
    )
    for row, connection_id in dispatch_rows:
        candidate = _mapping(row.get("candidate"))
        raw_proposal_lineage = candidate.get("proposal_lineage")
        raw_decision_lineage = candidate.get("decision_lineage")
        proposal_lineage = [
            str(value)
            for value in raw_proposal_lineage
            if isinstance(value, str)
        ] if isinstance(raw_proposal_lineage, list) else []
        decision_lineage = [
            str(value)
            for value in raw_decision_lineage
            if isinstance(value, str)
        ] if isinstance(raw_decision_lineage, list) else []
        all_shadow_excluded = (
            len(set(proposal_lineage)) == len(proposal_lineage)
            and sorted(decision_lineage)
            == sorted(f"decision:{value}:shadow-excluded" for value in proposal_lineage)
            if (
                isinstance(raw_proposal_lineage, list)
                and len(proposal_lineage) == len(raw_proposal_lineage)
                and isinstance(raw_decision_lineage, list)
                and len(decision_lineage) == len(raw_decision_lineage)
            )
            else None
        )
        relationships = candidate.get("relationships")
        if isinstance(relationships, list):
            observed_model_edges = len(
                MaintenanceAuthorizer.model_rows(
                    item for item in relationships if isinstance(item, Mapping)
                )
            )
            if observed_model_edges:
                model_counts["candidate"] = (
                    (model_counts["candidate"] or 0) + observed_model_edges
                )
        dispatch_summaries.append(
            {
                "dispatch_hash": _closed_hash(row.get("dispatch_id")),
                "run_hash": _closed_hash(row.get("run_id")),
                "connection_hash": _closed_hash(connection_id),
                "source_generation_hash": _closed_hash(
                    row.get("source_generation_id")
                ),
                "status": _fixture_dispatch_status(row.get("status")),
                "attempt_count": _safe_count(row.get("attempt_count")),
                "receipt_count": len(_rows(row.get("receipts"))),
                "relationship_count": len(
                    _rows(candidate.get("relationships"))
                ),
                "proposal_lineage_count": len(proposal_lineage),
                "shadow_excluded_count": sum(
                    value.endswith(":shadow-excluded")
                    for value in decision_lineage
                ),
                "all_model_proposals_shadow_excluded": all_shadow_excluded,
                "candidate_hash": _closed_hash(candidate),
            }
        )
    dispatch_summaries.sort(key=lambda row: str(row["dispatch_hash"]))

    snapshot_hash = (
        _hash(
            {
                "epoch_id": latest_epoch.get("epoch_id"),
                "registry_revision": latest_epoch.get("registry_revision"),
                "registry_hash": latest_epoch.get("registry_hash"),
                "member_order": order,
            }
        )
        if latest_epoch
        else ""
    )
    history = latest_epoch.get("selection_history", [])
    if not isinstance(history, list) or any(
        not isinstance(row, Mapping)
        or type(row.get("cursor_before")) is not int
        or type(row.get("cursor_after")) is not int
        or type(row.get("attempt")) is not int
        for row in history
    ):
        raise EvidenceCollectionError("selection_history_invalid")
    return {
        "fixture": {
            "drill_count": len(drills),
            "active_drill_count": len(active),
            "status": fixture_status,
            "drill_hash": _closed_hash(latest.get("drill_hash")),
            "owner_hash": _closed_hash(latest.get("owner_hash")),
            "fence_hash": _closed_hash(latest.get("fence")),
            "epoch_hash": _closed_hash(latest.get("epoch_id")),
            "record_count": len(connection_ids),
            "record_hashes": [_hash(value) for value in connection_ids],
            "control_hash": _closed_hash(fixture),
            "ttl_bounded": ttl_bounded,
            "valid_from_epoch": valid_from_epoch,
            "expires_at_epoch": expires_at_epoch,
            "cleanup_ids_prefixed": bool(connection_ids) and all(
                value.casefold().startswith("ontology-fixture-")
                for value in connection_ids
            ),
            "receipt_events": receipt_events,
            "receipt_count": len(receipts),
            "audit_hash": _closed_hash(receipts),
            "prepare_receipt_hash": _closed_hash(
                [
                    row
                    for row in receipts
                    if row.get("event") == "prepared"
                ]
            ),
            "cleanup_receipt_hash": _closed_hash(
                [
                    row
                    for row in receipts
                    if row.get("event") in {"cleaned", "swept"}
                ]
            ),
            "preparation_binding_verified": preparation_binding is not None,
            "preparation_intent_hash": (
                _hash(preparation_binding) if preparation_binding is not None else ""
            ),
            "preparation_connection_hashes": (
                [f"sha256:{value}" for value in prepare_hashes]
                if preparation_binding is not None
                else []
            ),
            "preparation_epoch_state_hash": (
                f"sha256:{prepare_epoch_hash}"
                if preparation_binding is not None
                else ""
            ),
            "retirement_binding_verified": retirement_binding is not None,
            "retirement_fence_hash": (
                _hash(retirement_binding) if retirement_binding is not None else ""
            ),
            "retirement_connection_hashes": retirement_connection_hashes,
            "retirement_epoch_state_hash": retirement_epoch_state_hash,
        },
        "registry": {
            "revision": registry_revision,
            "active_fixture_count": sum(
                row.get("is_active") is True for row in fixture_connections
            ),
            "fixture_record_hashes": [
                _hash(row.get("connection_id")) for row in fixture_connections
            ],
            "fixture_bindings_verified": fixture_bindings_verified,
            "fixture_content_hashes": fixture_content_hashes,
            "fixture_binding_hash": (
                _hash(
                    sorted(
                        fixture_connections,
                        key=lambda row: str(row.get("connection_id") or ""),
                    )
                )
                if fixture_bindings_verified
                else ""
            ),
        },
        "epoch": {
            "active_epoch_count": len(active_epochs),
            "epoch_count": len(matching_epochs),
            "total_epoch_count": len(epochs),
            "epoch_hash": _closed_hash(latest_epoch.get("epoch_id")),
            "snapshot_hash": snapshot_hash,
            "state_hash": _closed_hash(latest_epoch),
            "status": epoch_status if latest_epoch else "absent",
            "cursor": int(latest_epoch.get("cursor") or 0),
            "revision": int(latest_epoch.get("revision") or 0),
            "member_count": len(members),
            "members": member_rows,
            "selection_history": [
                {
                    "record_hash": _closed_hash(row.get("connection_id")),
                    "epoch_hash": _closed_hash(latest_epoch.get("epoch_id")),
                    "snapshot_hash": snapshot_hash,
                    "cursor_before": row.get("cursor_before"),
                    "cursor_after": row.get("cursor_after"),
                    "attempt": row.get("attempt"),
                    "outcome": (
                        "retrying"
                        if row.get("outcome") == "pending"
                        else row.get("outcome")
                        if row.get("outcome") in {
                            "succeeded", "duplicate", "exhausted_failure", "excluded",
                        }
                        else "unknown"
                    ),
                    "authorization_hash": _closed_hash(
                        row.get("authorization_receipt")
                    ),
                    "authorization_verified": _selection_authorization_verified(
                        row, expected_scopes, members
                    ),
                    "process_hash": _closed_hash(row.get("actor")),
                }
                for row in history
            ],
        },
        "runs": {
            "count": len(run_summaries),
            "fixture_count": fixture_run_count,
            "records": run_summaries,
        },
        "evidence_batches": {
            "count": len(batch_summaries),
            "records": batch_summaries,
            "injection_match_count": len(unique_injection_matches),
            "injection_resource_hash": (
                unique_injection_matches[0][0]
                if exact_injection_match
                else ""
            ),
            "injection_tag_hash": (
                unique_injection_matches[0][1]
                if exact_injection_match
                else ""
            ),
            "injection_scope_hash": (
                unique_injection_matches[0][2]
                if exact_injection_match
                else ""
            ),
        },
        "reconciliation": {
            "control_count": len(control_summaries),
            "controls": control_summaries,
            "result_count": len(result_summaries),
            "results": result_summaries,
        },
        "maintenance": {
            "commands": command_summaries,
            "audits": maintenance_audits,
        },
        "dispatch": {
            "count": len(dispatch_summaries),
            "records": dispatch_summaries,
            "model_edge_counts": model_counts,
            "fixture_activity": fixture_dispatch_activity,
        },
    }


def _required_environment() -> dict[str, str]:
    required = {
        "AZURE_CLIENT_ID",
        "AIOPS_EVIDENCE_OBJECT_ID",
        "AIOPS_EVIDENCE_SUBSCRIPTION_ID",
        "AIOPS_EVIDENCE_RESOURCE_GROUP",
        "AIOPS_EVIDENCE_API_URL",
        "AIOPS_EVIDENCE_API_SCOPE",
    }
    for root in ROOT_NAMES:
        prefix = f"AIOPS_EVIDENCE_{root.upper()}"
        required.update({f"{prefix}_WORKSPACE_ID", f"{prefix}_LAKEHOUSE_ID"})
    values = {name: os.environ.get(name, "").strip() for name in required}
    missing = sorted(name for name, value in values.items() if not value)
    if missing:
        raise EvidenceCollectionError(
            "fixed evidence environment is incomplete: " + ",".join(missing)
        )
    return values


def _token(credential: ManagedIdentityCredential, scope: str) -> str:
    token = credential.get_token(scope).token
    if not token:
        raise EvidenceCollectionError("managed identity returned an empty token")
    return token


def _request_json(
    method: str,
    url: str,
    *,
    token: str | None = None,
    json_body: Mapping[str, object] | None = None,
) -> object:
    is_arg_query = (
        method == "POST"
        and url.startswith(
            "https://management.azure.com/providers/"
            "Microsoft.ResourceGraph/resources?"
        )
        and json_body is not None
    )
    if method != "GET" and not is_arg_query:
        raise EvidenceCollectionError("collector permits only GET and fixed ARG query")
    if not url.startswith("https://"):
        raise EvidenceCollectionError("collector permits only HTTPS reads")
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    response = httpx.request(
        method,
        url,
        headers=headers,
        json=dict(json_body) if json_body is not None else None,
        timeout=30,
    )
    if response.status_code >= 400:
        raise EvidenceCollectionError(
            f"read-only evidence request failed with HTTP {response.status_code}"
        )
    if not response.content:
        return {"status": response.status_code}
    try:
        return response.json()
    except ValueError:
        return {"status": response.status_code, "content_hash": _hash(response.content)}


def _query_arg(env: Mapping[str, str], token: str) -> list[object]:
    query = (
        "resources | where resourceGroup =~ '"
        + env["AIOPS_EVIDENCE_RESOURCE_GROUP"].replace("'", "''")
        + "' | where type in~ ('microsoft.managedidentity/userassignedidentities',"
        "'microsoft.app/jobs') | project id, type, name, tags"
    )
    payload = _request_json(
        "POST",
        "https://management.azure.com/providers/Microsoft.ResourceGraph/resources"
        "?api-version=2022-10-01",
        token=token,
        json_body={
            "subscriptions": [env["AIOPS_EVIDENCE_SUBSCRIPTION_ID"]],
            "query": query,
            "options": {"$top": 100},
        },
    )
    rows = payload.get("data", []) if isinstance(payload, Mapping) else []
    return rows if isinstance(rows, list) else []


def _collect_arg(env: Mapping[str, str], token: str) -> dict[str, object]:
    rows = _query_arg(env, token)
    return {"count": len(rows), "hashes": sorted(_hash(row) for row in rows)}


def _collect_arg_with_facts(
    env: Mapping[str, str],
    token: str,
) -> tuple[dict[str, object], dict[str, object]]:
    rows = _query_arg(env, token)
    return (
        {"count": len(rows), "hashes": sorted(_hash(row) for row in rows)},
        summarize_arg_observation(
            rows,
            subscription_scope=env["AIOPS_EVIDENCE_SUBSCRIPTION_ID"],
        ),
    )


def _collect_fabric(env: Mapping[str, str], token: str) -> dict[str, object]:
    observations: list[object] = []
    for root in ROOT_NAMES:
        prefix = f"AIOPS_EVIDENCE_{root.upper()}"
        workspace = env[f"{prefix}_WORKSPACE_ID"]
        item = env[f"{prefix}_LAKEHOUSE_ID"]
        observations.append(
            _request_json(
                "GET",
                f"https://api.fabric.microsoft.com/v1/workspaces/{workspace}"
                f"/items/{item}",
                token=token,
            )
        )
    return {
        "count": len(observations),
        "hashes": [_hash(row) for row in observations],
    }


def _read_json_document(
    client: FileSystemClient,
    path: str,
    *,
    max_bytes: int = 2_000_000,
) -> Mapping[str, object]:
    """Read one bounded JSON document without exposing its body."""

    try:
        file = client.get_file_client(path)
        properties = file.get_file_properties()
        if properties.size > max_bytes:
            raise EvidenceCollectionError("fixed OneLake document exceeds evidence bound")
        etag = getattr(properties, "etag", None)
        if not isinstance(etag, str) or not etag.strip():
            raise EvidenceCollectionError("fixed OneLake document etag unavailable")
        body = file.download_file(
            offset=0, length=max_bytes + 1, etag=etag,
            match_condition=MatchConditions.IfNotModified,
        ).readall()
    except EvidenceCollectionError:
        raise
    except Exception as exc:
        status_code = getattr(exc, "status_code", None)
        if status_code == 404:
            return {}
        raise EvidenceCollectionError("fixed OneLake document read failed") from exc
    if len(body) > max_bytes:
        raise EvidenceCollectionError("fixed OneLake document exceeds evidence bound")
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceCollectionError("fixed OneLake document is not JSON") from exc
    if not isinstance(payload, Mapping):
        raise EvidenceCollectionError("fixed OneLake document is not an object")
    return payload


def _list_fixed_paths(
    client: FileSystemClient,
    *,
    path: str,
    root: str,
) -> list[object]:
    try:
        return list(client.get_paths(path=path, recursive=True))
    except Exception as exc:
        if getattr(exc, "status_code", None) == 404:
            return []
        raise EvidenceCollectionError(
            f"OneLake read failed for fixed {root} root"
        ) from exc


def _collect_inventory_source_snapshots(
    client: FileSystemClient,
    *,
    lakehouse: str,
    state: Mapping[str, object],
    fixture_ids: set[str],
) -> dict[str, object]:
    tagged_run_ids = {
        str(row.get("run_id") or "")
        for row in _rows(state.get("evidence_batches"))
        if row.get("status") == "dispatched"
        and any(
            _entity_injection_match(entity, fallback_scope=row.get("scope"))
            is not None
            for entity in _rows(_mapping(row.get("batch")).get("changed_entities"))
        )
    }
    runs = [
        row
        for row in _rows(state.get("runs"))
        if row.get("status") == "succeeded"
        and row.get("connection_id") in fixture_ids
        and row.get("run_id") in tagged_run_ids
    ]
    if len(runs) > MAX_INVENTORY_SOURCE_SNAPSHOTS:
        raise EvidenceCollectionError("source_snapshot_limit_exceeded")
    records: list[dict[str, object]] = []
    for run in runs:
        digest = _source_snapshot_digest(run)
        if not digest:
            continue
        snapshot = _read_json_document(
            client,
            f"{lakehouse}/Files/aiops/ontology/state/"
            f"ontology/source-snapshots/{digest}.json",
            max_bytes=128 * 1024 * 1024,
        )
        if snapshot:
            records.append(_summarize_inventory_source_snapshot(run, snapshot))
    records.sort(key=lambda row: str(row["run_hash"]))
    return {"records": records}


def _collect_onelake(
    env: Mapping[str, str],
    credential: ManagedIdentityCredential,
) -> tuple[dict[str, object], dict[str, object]]:
    hashes: list[str] = []
    clients: dict[str, FileSystemClient] = {}
    for root in ROOT_NAMES:
        prefix = f"AIOPS_EVIDENCE_{root.upper()}"
        workspace = env[f"{prefix}_WORKSPACE_ID"]
        lakehouse = env[f"{prefix}_LAKEHOUSE_ID"]
        client = FileSystemClient(
            account_url=f"https://{ONELAKE_HOST}",
            file_system_name=workspace,
            credential=credential,
        )
        clients[root] = client
        for relative_path in ROOT_PATHS[root]:
            full_path = f"{lakehouse}/{relative_path}"
            rows = _list_fixed_paths(
                client,
                path=full_path,
                root=root,
            )
            hashes.append(
                _hash(
                    {
                        "root": root,
                        "path_hash": _hash(relative_path),
                        "entries": sorted(
                            _hash(
                                {
                                    "name": getattr(row, "name", ""),
                                    "is_directory": bool(
                                        getattr(row, "is_directory", False)
                                    ),
                                    "size": int(
                                        getattr(row, "content_length", 0) or 0
                                    ),
                                    "etag": str(getattr(row, "etag", "") or ""),
                                }
                            )
                            for row in rows
                        ),
                    }
                )
            )
    state_lakehouse = env["AIOPS_EVIDENCE_STATE_LAKEHOUSE_ID"]
    fixture = _read_json_document(
        clients["state"],
        f"{state_lakehouse}/Files/aiops/validation/fixture-control/"
        "ontology/validation-fixtures.json",
    )
    registry = _read_json_document(
        clients["state"],
        f"{state_lakehouse}/Files/aiops/validation/connection-registry/"
        "state/subscription_connections.json",
    )
    state = _read_json_document(
        clients["state"],
        f"{state_lakehouse}/Files/aiops/ontology/state/"
        "ontology/coordinator-state.json",
        max_bytes=128 * 1024 * 1024,
    )
    command_lakehouse = env["AIOPS_EVIDENCE_COMMAND_LAKEHOUSE_ID"]
    commands = _read_json_document(
        clients["command"],
        f"{command_lakehouse}/Files/aiops/ontology/commands/"
        "ontology/command-intake.json",
        max_bytes=16 * 1024 * 1024,
    )
    dispatch_lakehouse = env["AIOPS_EVIDENCE_DISPATCH_LAKEHOUSE_ID"]
    dispatch = _read_json_document(
        clients["dispatch"],
        f"{dispatch_lakehouse}/Files/aiops/ontology/dispatch/"
        "ontology/publisher-dispatches.json",
        max_bytes=128 * 1024 * 1024,
    )
    facts = summarize_lifecycle_documents(
        fixture=fixture,
        registry=registry,
        state=state,
        dispatch=dispatch,
        commands=commands,
    )
    drills = fixture_control_records(fixture)
    latest_drill = drills[-1] if drills else {}
    connection_ids = latest_drill.get("connection_ids")
    fixture_ids = (
        set(connection_ids)
        if is_canonical_fixture_identity(latest_drill.get("drill_id"), connection_ids)
        else set()
    )
    facts["inventory_sources"] = _collect_inventory_source_snapshots(
        clients["state"],
        lakehouse=state_lakehouse,
        state=state,
        fixture_ids=fixture_ids,
    )
    return {"count": len(hashes), "hashes": hashes}, facts


def _probe_maintenance_denial(
    env: Mapping[str, str],
    token: str,
    identity_hash: str,
) -> dict[str, object]:
    base = env["AIOPS_EVIDENCE_API_URL"].rstrip("/")
    url = (
        f"{base}/api/v1/ontology-discovery/connections/"
        "phase13-denial-probe/maintenance/full-reconciliation-due"
    )
    response = httpx.post(
        url,
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        json={
            "expected_revision": 0,
            "reason": "phase13-read-only-denial-proof",
            "idempotency_key": "phase13-read-only-denial-proof",
            "cadence_seconds": 3600,
        },
        timeout=30,
    )
    if response.status_code != 403:
        raise EvidenceCollectionError("maintenance_denial")
    try:
        payload = response.json()
    except ValueError as exc:
        raise EvidenceCollectionError("maintenance_denial") from exc
    error = payload.get("error") if isinstance(payload, Mapping) else None
    if not isinstance(error, Mapping) or error.get("code") != "forbidden":
        raise EvidenceCollectionError("maintenance_denial")
    return {
        "source": "authenticated_api",
        "general_operator_status": 403,
        "identity_hash": identity_hash,
    }


def collect() -> dict[str, object]:
    env = _required_environment()
    credential = ManagedIdentityCredential(client_id=env["AZURE_CLIENT_ID"])
    try:
        management_token = _token(credential, MANAGEMENT_SCOPE)
        identity = decode_identity_claims(management_token)
        if identity["object_id_hash"] != _hash(env["AIOPS_EVIDENCE_OBJECT_ID"]):
            raise EvidenceCollectionError("identity_binding")
        try:
            onelake_observation, facts = _collect_onelake(env, credential)
        except EvidenceCollectionError as exc:
            raise EvidenceCollectionError("onelake_read") from exc
        try:
            arg_observation, arg_facts = _collect_arg_with_facts(
                env,
                management_token,
            )
        except EvidenceCollectionError as exc:
            raise EvidenceCollectionError("arg_read") from exc
        try:
            fabric_observation = _collect_fabric(
                env,
                _token(credential, FABRIC_SCOPE),
            )
        except EvidenceCollectionError as exc:
            raise EvidenceCollectionError("fabric_read") from exc
        try:
            maintenance_denial = _probe_maintenance_denial(
                env,
                _token(credential, env["AIOPS_EVIDENCE_API_SCOPE"]),
                identity["object_id_hash"],
            )
        except EvidenceCollectionError as exc:
            raise EvidenceCollectionError("maintenance_denial") from exc
        facts = {**facts, "maintenance_denial": maintenance_denial}
        observations = {
            "arg": arg_observation,
            "fabric": fabric_observation,
            "onelake": onelake_observation,
        }
        facts["arg"] = arg_facts
        return build_closed_record(
            identity=identity,
            observations=observations,
            capabilities=EXPECTED_CAPABILITIES,
            facts=facts,
        )
    finally:
        credential.close()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Collect fixed read-only Phase 13 evidence."
    )
    parser.add_argument("--emit-console-record", action="store_true", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    _parser().parse_args(argv)
    try:
        record = collect()
    except EvidenceCollectionError as exc:
        reason_code = (
            str(exc)
            if str(exc) in FAILURE_CODES
            else "evidence_contract"
        )
        record = {
            "schema_version": "ontology-evidence-read.v1",
            "mode": "fixed-read-only",
            "sanitized": True,
            "status": "FAIL",
            "reason_code": reason_code,
            "reason_hash": _hash(
                {"type": type(exc).__name__, "code": reason_code}
            ),
        }
        print(json.dumps(record, sort_keys=True, separators=(",", ":")))
        return 1
    print(json.dumps(record, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
