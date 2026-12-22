from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import sys
import unicodedata
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, BinaryIO

import pyarrow as pa
import pyarrow.parquet as pq

from .bounded_reads import (
    BoundedReadConflictError,
    BoundedReadLimitError,
    BoundedReadUnsupportedError,
)
from .fs import is_onelake_uri
from .locking import RunLock
from .onelake_documents import (
    DocumentConflictError,
    DocumentSnapshot,
    OneLakeDocumentStore,
)
from .renewing_run import RenewableLeaseGuard, renewing_run_lock

_VOLATILE_KEYS = {
    "createdTimestamp",
    "lastObservedTimestamp",
    "observedAt",
    "generatedAt",
    "runId",
    "ingested_at",
    "run_id",
    "observed_at",
}

_POINTER_NAME = "current.json"
_COMPATIBILITY_ALIAS_VERSION = "ontology-generation-alias/v1"
_PARQUET_BATCH_SIZE = 512
COMBINED_ACTIVATION_QUERY_VERSION = "combined-subscription-connections-v1"
SOURCE_PROVENANCE_CONTRACT = "combined-source-provenance/v1"
_MANIFEST_DERIVED_FIELDS = frozenset(
    {"changedDatasets", "contentHash", "datasets", "integrityHash"}
)
_MONITOR_FILE = "._aiops_monitor_lineage.json"
_MONITOR_SCHEMA = "monitor-lineage/v1"
_MONITOR_LIMITS = {"activation_input": 512 * 1024, "situation_current": 8 * 1024 * 1024}
_MONITOR_FACT_DATASETS = frozenset({
    "entities/Resource", "entities/ResourceGroup", "changes/resource_changes", "relationships/relationships",
})
_MONITOR_DECLARATION_FIELDS = {
    "schema_version", "kind", "owner_run_id", "owner_root", "consumer_role",
    "ordinary_manifest_digest", "integrity_digest",
}
_MONITOR_BODY_FIELDS = {"source_bindings", "coverage", "bundles", "fact_membership"}
_MONITOR_QUERY = "monitor_alert_lineage"
_MONITOR_QUERY_VERSION = "arg-monitor-alert-lineage-v1"
MONITOR_CHANGE_ATTESTATION = "publisher_attested_complete"
_MONITOR_INVENTORY_TYPES = {"Resource", "VirtualMachine", "ArcServer"}
_MONITOR_OWNERSHIP = {"owner_key", "scope"}
_MONITOR_PROVENANCE = {"source_family", "query_version", "observed_at", "ingested_at"}
_MONITOR_COVERAGE_FIELDS = {
    "state", "query", "version", "scope", "resource_id", "resource_membership",
    "window_start", "window_end", "acquisition_attempted_at", "acquisition_completed_at", "expires_at",
    "pages_fetched", "max_pages", "page_size", "row_count", "provider_verified", "bundle_membership",
}
_MONITOR_CHILD_FIELDS = {
    "incident": {"id", "entity_type", "source_id", "alert_state", "severity"},
    "situation": {"id", "entity_type", "title", "incident_id", "resource_id", "priority"},
    "evidence": {"id", "entity_type", "situation_id", "source_id", "resource_id", "alert_state", "severity"},
    "audit": {"id", "situation_id", "event_type", "evidence_id"},
    "source_status": {"id", "situation_id", "status", "availability"},
}
logger = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class MonitorLineagePublication:
    """Private, local-only input to the existing fenced generation transaction."""

    owner_root: Path
    consumer_role: str
    body: dict[str, Any]


def unavailable_monitor_lineage() -> dict[str, Any]:
    return {
        "source_bindings": {},
        "coverage": {"state": "unavailable"},
        "bundles": [],
        "fact_membership": {
            "change_state": "unavailable", "edge_state": "unavailable",
            "changes": [], "edges": [], "endpoints": [],
        },
    }


def _monitor_timestamp(text: Any) -> datetime:
    if not isinstance(text, str) or not text.endswith("Z"):
        raise ValueError("Monitor proof timestamp must be UTC")
    time = datetime.fromisoformat(text)
    if time.astimezone(UTC).isoformat().replace("+00:00", "Z") != text:
        raise ValueError("Monitor proof timestamp must be canonical")
    return time


def _monitor_fact(member: Any, types: set[str]) -> bool:
    return (
        isinstance(member, dict) and set(member) == {"type", "key", "digest"}
        and isinstance(member["type"], str) and member["type"] in types
        and isinstance(member["key"], str) and bool(member["key"])
        and isinstance(member["digest"], str) and re.fullmatch(r"[a-f0-9]{64}", member["digest"]) is not None
    )


def _monitor_change_partition_proved(paging: Mapping[str, Any], change_keys: Iterable[str]) -> bool:
    from onboarding.arg_partitioning import (
        HASH_PARTITION_ALGORITHM,
        HASH_PARTITION_COUNTS,
        hash_partition_index,
    )

    partitioning = paging.get("hash_partitioning")
    pages = paging["pages_fetched"]
    if pages == 1:
        return partitioning is None
    if pages not in HASH_PARTITION_COUNTS or not isinstance(partitioning, Mapping):
        return False
    counts = partitioning.get("row_counts")
    if (
        partitioning.get("algorithm") != HASH_PARTITION_ALGORITHM
        or not isinstance(counts, list) or len(counts) != pages
        or any(type(count) is not int or not 0 <= count <= paging["page_size"] for count in counts)
        or sum(counts) != paging["row_count"]
        or any(type(partitioning.get(field)) is not int or partitioning[field] != paging["row_count"]
               for field in ("initial_total", "final_total"))
    ):
        return False
    claimed = Counter(hash_partition_index(key, pages) for key in change_keys)
    return all(count <= counts[bucket] for bucket, count in claimed.items())


def _monitor_receipt_matches(
    receipt: Any, query: str, inventory: Mapping[str, Any], until: datetime, *,
    change_keys: Iterable[str] = (),
) -> bool:
    if (
        not isinstance(receipt, dict)
        or set(receipt) != {"query", "version", "subscription", "attempted_at", "completed_at", "row_count"}
        or receipt["query"] != query or receipt["version"] != "1.0.0"
        or receipt["subscription"] != inventory["subscriptions"]
        or type(receipt["row_count"]) is not int or receipt["row_count"] <= 0
    ):
        return False
    outcomes = inventory.get("queries")
    if not isinstance(outcomes, list):
        return False
    matches = [
        item for item in outcomes if isinstance(item, Mapping) and item.get("query_name") == query
    ]
    if len(matches) != 1:
        return False
    item = matches[0]
    paging = item.get("paging")
    if not isinstance(paging, Mapping) or not all(
        type(paging.get(field)) is int for field in ("pages_fetched", "max_pages", "page_size", "row_count")
    ):
        return False
    pages = paging["pages_fetched"]
    attempted = _monitor_timestamp(receipt["attempted_at"])
    completed = _monitor_timestamp(receipt["completed_at"])
    return (
        item.get("outcome_name") == item.get("source_family") == query
        and item.get("connection_id") == inventory["connection_id"]
        and item.get("scope") == receipt["subscription"] and item.get("status") == "complete"
        and paging.get("complete") is True and paging.get("provider_verified") is True
        and 1 <= pages <= paging["max_pages"]
        and receipt["row_count"] == paging["row_count"] <= pages * paging["page_size"]
        and item.get("sequence") == f"{receipt['version']}:{pages}:{receipt['row_count']}"
        and (query != "resource_changes" or _monitor_change_partition_proved(paging, change_keys))
        and until <= attempted <= completed < until + timedelta(hours=24)
        and isinstance(item.get("attempted_at"), str) and datetime.fromisoformat(item["attempted_at"]) == attempted
        and isinstance(item.get("completed_at"), str) and datetime.fromisoformat(item["completed_at"]) == completed
    )


def _monitor_source_binding_shape(body: dict[str, Any], manifest: Mapping[str, Any]) -> bool:
    binding, coverage = body["source_bindings"], body["coverage"]
    scope = coverage.get("scope")
    inventory = manifest.get("ontologyInventory")
    if (
        set(binding) != {"run_id", "scope", "inventory", "changes", "containers"}
        or binding["run_id"] != manifest.get("runId") or binding["scope"] != scope
        or set(coverage) != _MONITOR_COVERAGE_FIELDS
        or not isinstance(scope, dict) or set(scope) != {"connection_id", "tenant_id", "subscription_id", "region"}
        or not all(isinstance(value, str) and value and value == value.strip() for value in scope.values())
        or not isinstance(inventory, Mapping)
        or inventory.get("generation_id") != binding["run_id"]
        or inventory.get("connection_id") != scope["connection_id"]
        or inventory.get("tenant_id") != scope["tenant_id"]
        or inventory.get("subscriptions") != [scope["subscription_id"]]
        or coverage["query"] != _MONITOR_QUERY or coverage["version"] != _MONITOR_QUERY_VERSION
    ):
        return False
    subscription = scope["subscription_id"]
    resource = coverage["resource_id"]
    root = coverage["resource_membership"]
    since, until, attempted, completed, expires = (
        _monitor_timestamp(coverage[key]) for key in
        ("window_start", "window_end", "acquisition_attempted_at", "acquisition_completed_at", "expires_at")
    )
    if (
        not isinstance(resource, str) or resource != resource.casefold()
        or not resource.startswith(f"/subscriptions/{subscription.casefold()}/")
        or not _monitor_fact(root, _MONITOR_INVENTORY_TYPES) or root["key"] != resource
        or since != until - timedelta(hours=24) or not until <= attempted <= completed < expires
        or coverage["window_end"] != manifest.get("startedAt")
        or expires != until + timedelta(hours=24)
        or not _monitor_receipt_matches(
            binding["changes"], "resource_changes", inventory, until,
            change_keys=(member["key"] for member in body["fact_membership"]["changes"]),
        )
    ):
        return False
    if binding["containers"] is not None and not _monitor_receipt_matches(
        binding["containers"], "resource_containers", inventory, until,
    ):
        return False
    if inventory.get("identity_source") == "inventory":
        scan = binding["inventory"]
        return (
            isinstance(scan, dict) and scan == inventory.get("identity_scan")
            and scan.get("complete") is True and scan.get("scope") == {"subscription": [subscription]}
            and bool(scan.get("generation_id")) and type(scan.get("row_count")) is int and scan["row_count"] > 0
        )
    return _monitor_receipt_matches(binding["inventory"], "resources", inventory, until)


def _monitor_owned_bundle(bundle: dict[str, Any], coverage: dict[str, Any]) -> bool:
    from situations.materializer import monitor_bundle_ids, monitor_time_in_window
    from situations.models import stable_id

    scope, owner = coverage["scope"], bundle["owner_key"]
    for kind, fields in _MONITOR_CHILD_FIELDS.items():
        child = bundle[kind]
        if (
            not isinstance(child, dict) or set(child) != fields | _MONITOR_OWNERSHIP | _MONITOR_PROVENANCE
            or child["scope"] != scope or child["owner_key"] != owner
            or any(not isinstance(child[key], str) or not child[key] for key in fields | _MONITOR_PROVENANCE)
            or child["source_family"] != _MONITOR_QUERY or child["query_version"] != _MONITOR_QUERY_VERSION
        ):
            return False
    incident, situation, evidence = bundle["incident"], bundle["situation"], bundle["evidence"]
    audit, source = bundle["audit"], bundle["source_status"]
    ids = {incident["id"], situation["id"], evidence["id"], audit["id"], source["id"]}
    if (
        len(ids) != 5 or (incident["entity_type"], situation["entity_type"], evidence["entity_type"])
        != ("Incident", "Situation", "MonitorAlert")
        or situation["incident_id"] != incident["id"] or audit["evidence_id"] != evidence["id"]
        or any(child["situation_id"] != situation["id"] for child in (evidence, audit, source))
        or incident["source_id"] != evidence["source_id"]
        or re.fullmatch(
            rf"/subscriptions/{re.escape(scope['subscription_id'])}/providers/microsoft\.alertsmanagement"
            r"/alerts/[a-z0-9_][a-z0-9_.-]{0,255}", incident["source_id"], re.IGNORECASE | re.ASCII,
        ) is None
        or incident["alert_state"] not in {"New", "Acknowledged", "Closed", "unknown"}
        or incident["severity"] not in {"Sev0", "Sev1", "Sev2", "Sev3", "Sev4", "unknown"}
        or any(incident[key] != evidence[key] for key in ("alert_state", "severity"))
        or situation["title"] != "Azure Monitor alert" or situation["priority"] not in {"P1", "P2", "P3"}
        or situation["resource_id"] != coverage["resource_id"] or evidence["resource_id"] != coverage["resource_id"]
        or audit["event_type"] != "materialized" or (source["status"], source["availability"]) != ("succeeded", "available")
        or any(any(child[field] != incident[field] for field in _MONITOR_PROVENANCE)
               for child in (situation, evidence, audit, source))
        or _monitor_timestamp(incident["ingested_at"]) < _monitor_timestamp(coverage["acquisition_completed_at"])
    ):
        return False
    expected_ids = monitor_bundle_ids(scope, incident["source_id"])
    if (
        owner != expected_ids["owner_key"]
        or any(bundle[kind]["id"] != expected_ids[kind] for kind in _MONITOR_CHILD_FIELDS)
        or not monitor_time_in_window(
            incident["observed_at"], _monitor_timestamp(coverage["window_start"]),
            _monitor_timestamp(coverage["window_end"]),
        )
    ):
        return False
    links = bundle["links"]
    if not isinstance(links, list) or len(links) != 2:
        return False
    expected = [("Incident", incident["id"]), (coverage["resource_membership"]["type"], coverage["resource_id"])]
    for link, (entity_type, entity_id) in zip(links, expected, strict=True):
        if (
            not isinstance(link, dict) or set(link) != _MONITOR_OWNERSHIP | {
                "id", "situation_id", "entity_type", "entity_id", "evidence_id", "quality",
            }
            or link["scope"] != scope or link["owner_key"] != owner or link["quality"] != "resolved"
            or (link["entity_type"], link["entity_id"]) != (entity_type, entity_id)
            or link["situation_id"] != situation["id"] or link["evidence_id"] != evidence["id"]
            or link["id"] != stable_id("link", situation["id"], entity_type, entity_id) or link["id"] in ids
        ):
            return False
        ids.add(link["id"])
    return True


def _monitor_body_shape(body: object, role: str, manifest: Mapping[str, Any]) -> bool:
    if not isinstance(body, dict) or set(body) != _MONITOR_BODY_FIELDS:
        return False
    coverage, bundles = body["coverage"], body["bundles"]
    if not (
        isinstance(coverage, dict) and isinstance(bundles, list)
        and isinstance(body["source_bindings"], dict) and isinstance(body["fact_membership"], dict)
    ):
        return False
    state = coverage.get("state")
    if state == "unavailable":
        return body == unavailable_monitor_lineage()
    if role == "activation_input":
        facts = body["fact_membership"]
        if (
            state not in {"covered_zero", "positive"} or len(bundles) > 20
            or bool(bundles) != (state == "positive")
            or any(type(coverage.get(key)) is not int for key in ("row_count", "pages_fetched", "max_pages", "page_size"))
            or coverage.get("row_count") != len(bundles)
            or coverage.get("provider_verified") is not True
            or (coverage.get("pages_fetched"), coverage.get("max_pages"), coverage.get("page_size")) != (1, 1, 21)
            or set(facts) != {"changes", "edges", "endpoints", "change_state", "edge_state"}
            or facts["change_state"] != MONITOR_CHANGE_ATTESTATION
            or facts["edge_state"] not in {"complete", "partial"}
            or any(not isinstance(facts[key], list) or not minimum <= len(facts[key]) <= maximum
                   for key, minimum, maximum in (("changes", 1, 20), ("edges", 0, 10), ("endpoints", 1, 11)))
        ):
            return False
        for key, kinds in (
            ("changes", {"Change"}), ("edges", {"Relationship"}),
            ("endpoints", _MONITOR_INVENTORY_TYPES | {"ResourceGroup"}),
        ):
            if not all(_monitor_fact(member, kinds) for member in facts[key]):
                return False
            keys = [member["key"] for member in facts[key]]
            if keys != sorted(set(keys)):
                return False
        if (
            not _monitor_source_binding_shape(body, manifest)
            or coverage["resource_membership"] not in facts["endpoints"]
            or len(facts["changes"]) > body["source_bindings"]["changes"]["row_count"]
        ):
            return False
        bundle_membership = []
        seen: set[str] = set()
        child_ids: set[str] = set()
        for bundle in bundles:
            if not isinstance(bundle, dict) or set(bundle) != {
                "owner_key", "incident", "situation", "evidence", "links", "audit", "source_status",
            }:
                return False
            owner = bundle["owner_key"]
            if not isinstance(owner, str) or not owner or owner in seen or not _monitor_owned_bundle(bundle, coverage):
                return False
            owned_ids = {bundle[kind]["id"] for kind in _MONITOR_CHILD_FIELDS} | {link["id"] for link in bundle["links"]}
            if not child_ids.isdisjoint(owned_ids):
                return False
            child_ids.update(owned_ids)
            seen.add(owner)
            bundle_membership.append({"key": owner, "digest": _canonical_hash(bundle)})
        return (
            coverage.get("bundle_membership") == bundle_membership
            and [entry["key"] for entry in bundle_membership] == sorted(seen)
        )
    if state == "covered_zero":
        return not bundles and coverage.get("bundle_membership") == []
    return state == "positive" and bool(bundles) and all(isinstance(item, dict) for item in bundles)


@dataclass(frozen=True)
class _MonitorStoredFact:
    digest: str
    subject: str = ""
    target: str = ""
    region: str = ""


@dataclass(frozen=True)
class _MonitorFactIndex:
    members: Mapping[tuple[str, str], _MonitorStoredFact | None]
    edge_counts: Mapping[str, int]


def _monitor_fact_index(
    rows_by_dataset: Mapping[str, list[dict[str, Any]]],
    manifest: Mapping[str, Any],
    wanted: set[tuple[str, str]] | None = None,
) -> _MonitorFactIndex:
    """Project committed facts; only the publisher's typed outcome proves exact fresh acquisition."""
    from onboarding.inventory_coverage import _foreign_arm_subscription
    from situations.materializer import monitor_time_in_window

    members: dict[tuple[str, str], _MonitorStoredFact | None] = {}
    edge_counts: dict[str, int] = {}
    result = _MonitorFactIndex(MappingProxyType(members), MappingProxyType(edge_counts))
    inventory = manifest.get("ontologyInventory")
    if not isinstance(inventory, Mapping):
        return result
    subscriptions = inventory.get("subscriptions")
    tenant, connection = inventory.get("tenant_id"), inventory.get("connection_id")
    if (
        not isinstance(subscriptions, list) or len(subscriptions) != 1
        or not all(isinstance(value, str) and value for value in (subscriptions[0], tenant, connection))
    ):
        return result
    subscription = subscriptions[0].casefold()
    prefix = f"/subscriptions/{subscription}/"
    stamp = manifest.get("startedAt")
    try:
        until = _monitor_timestamp(stamp)
        since = until - timedelta(hours=24)
    except (ValueError, OverflowError):
        return result  # An ordinary generation need not carry a private proof window.

    def remember(
        kind: str, identity: Any, row: Mapping[str, Any], eligible: bool, *,
        subject: str = "", target: str = "", region: str = "",
    ) -> None:
        if not isinstance(identity, str) or not identity:
            return
        key = (kind, identity)
        if wanted is None or key in wanted:
            members[key] = (
                _MonitorStoredFact(_canonical_hash(row), subject, target, region)
                if eligible and key not in members else None
            )

    possible_roots: set[str] = set()
    for row in rows_by_dataset.get("changes/resource_changes", ()):
        identity, target = row.get("id"), row.get("targetResourceId")
        props = row.get("properties")
        raw_target = props.get("targetResourceId") if isinstance(props, Mapping) else None
        attributes = props.get("changeAttributes") if isinstance(props, Mapping) else None
        eligible = (
            isinstance(target, str) and target.startswith(prefix)
            and not _foreign_arm_subscription(identity, subscription)
            and row.get("connection_id") == connection and row.get("sourceSystem") == "arg:ResourceChanges"
            and row.get("lastObservedTimestamp") == stamp
            and isinstance(raw_target, str) and raw_target.casefold() == target
            and props.get("changeType") == row.get("changeType")
            and row.get("changeType") in ("Create", "Update", "Delete")
            and isinstance(attributes, Mapping) and attributes.get("timestamp") == row.get("changedAt")
            and monitor_time_in_window(row.get("changedAt"), since, until)
        )
        if eligible:
            possible_roots.add(target)
        remember("Change", identity, row, eligible, subject=target if eligible else "")

    possible_groups: set[str] = set()
    for row in rows_by_dataset.get("relationships/relationships", ()):
        subject, target = row.get("subjectId"), row.get("objectId")
        candidate = (
            isinstance(subject, str) and subject in possible_roots
            and row.get("predicate") == "belongsTo" and row.get("source") == "arg:Resources"
        )
        if candidate:
            edge_counts[subject] = edge_counts.get(subject, 0) + 1
        eligible = (
            candidate and isinstance(target, str) and target.startswith(prefix)
            and row.get("schemaVersion") == "1.0.0" and row.get("assertionState") == "accepted"
            and row.get("lastObservedTimestamp") == stamp
        )
        if eligible:
            possible_groups.add(target)
        remember(
            "Relationship", row.get("relationshipId"), row, eligible,
            subject=subject if eligible else "", target=target if eligible else "",
        )

    for kind in sorted(_MONITOR_INVENTORY_TYPES | {"ResourceGroup"}):
        group = kind == "ResourceGroup"
        keys = possible_groups if group else possible_roots
        source = "arg:ResourceContainers" if group else "arg:Resources"
        for row in rows_by_dataset.get(f"entities/{kind}", ()):
            identity, source_id = row.get("id"), row.get("sourceId")
            if not isinstance(identity, str) or identity not in keys:
                continue
            region = row.get("location")
            row_tenant, row_subscription = row.get("tenantId"), row.get("subscriptionId")
            eligible = (
                isinstance(source_id, str) and source_id.casefold() == identity
                and row.get("connection_id") == connection
                and isinstance(row_tenant, str) and row_tenant.casefold() == tenant.casefold()
                and isinstance(row_subscription, str) and row_subscription.casefold() == subscription
                and row.get("sourceSystem") == source and row.get("lastObservedTimestamp") == stamp
                and isinstance(region, str) and re.fullmatch(r"[a-z][a-z0-9-]{1,39}", region, re.ASCII | re.IGNORECASE)
                and region.casefold() not in {"unknown", "global", "unavailable", "none"}
            )
            remember(kind, identity, row, bool(eligible), region=region.casefold() if eligible else "")
    return result


def _monitor_claimed_facts(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [member for key in ("changes", "edges", "endpoints") for member in body["fact_membership"][key]]


def _monitor_facts_match(body: dict[str, Any], index: _MonitorFactIndex | None) -> bool:
    coverage, facts = body["coverage"], body["fact_membership"]
    if coverage["state"] == "unavailable":
        return True
    if index is None:
        return False

    def verified(member: Mapping[str, str]) -> _MonitorStoredFact | None:
        stored = index.members.get((member["type"], member["key"]))
        return stored if stored is not None and stored.digest == member["digest"] else None

    root = coverage["resource_id"]
    root_member = verified(coverage["resource_membership"])
    if root_member is None or root_member.region != coverage["scope"]["region"]:
        return False
    for member in facts["changes"]:
        change = verified(member)
        if change is None or change.subject != root:
            return False
    targets: set[str] = set()
    if facts["edges"] and body["source_bindings"]["containers"] is None:
        return False
    for member in facts["edges"]:
        edge = verified(member)
        if edge is None or edge.subject != root:
            return False
        targets.add(edge.target)
    if facts["edge_state"] == "complete" and (
        not targets or len(facts["edges"]) != index.edge_counts.get(root)
    ):
        return False
    groups = [member for member in facts["endpoints"] if member != coverage["resource_membership"]]
    return {member["key"] for member in groups} == targets and all(
        member["type"] == "ResourceGroup" and verified(member) is not None for member in groups
    )


def _monitor_wire(
    publication: MonitorLineagePublication, manifest: dict[str, Any], datasets: Mapping[str, list[dict[str, Any]]],
) -> str:
    declaration = {
        "schema_version": _MONITOR_SCHEMA,
        "kind": "monitor_lineage",
        "owner_run_id": manifest["runId"],
        "owner_root": str(publication.owner_root),
        "consumer_role": publication.consumer_role,
        "ordinary_manifest_digest": manifest["integrityHash"],
    }
    limit = _MONITOR_LIMITS[publication.consumer_role]
    encoder = json.JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)

    def bounded(body: dict[str, Any]) -> str:
        envelope = {"declaration": {**declaration, "integrity_digest": "0" * 64}, "body": body}
        size = 1  # newline
        for chunk in encoder.iterencode(envelope):
            size += len(chunk.encode("utf-8"))
            if size > limit:
                raise ValueError("Monitor proof exceeds its byte limit")
        digest = _canonical_hash({"declaration": declaration, "body": body})
        envelope["declaration"]["integrity_digest"] = digest
        return encoder.encode(envelope) + "\n"

    try:
        body = publication.body
        if _monitor_body_shape(body, publication.consumer_role, manifest):
            if publication.consumer_role != "activation_input" or body["coverage"]["state"] == "unavailable":
                return bounded(body)
            wanted = {(member["type"], member["key"]) for member in _monitor_claimed_facts(body)}
            if _monitor_facts_match(body, _monitor_fact_index(datasets, manifest, wanted)):
                return bounded(body)
    except (TypeError, ValueError, OverflowError, RecursionError):
        logger.warning("Private Monitor proof unavailable: invalid_or_oversized_source_proof")
    else:
        logger.warning("Private Monitor proof unavailable: invalid_source_proof")
    return bounded(unavailable_monitor_lineage())


def _unique_monitor_members(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Monitor proof contains duplicate members")
    return result


def _monitor_component(name: str) -> str:
    # Case/normalization-insensitive local filesystems and Win32 trim/stream aliases.
    folded = unicodedata.normalize("NFKC", name).casefold()
    visible = "".join(
        char for char in folded
        if unicodedata.category(char) != "Cf" and char not in "\u034f\ufe0e\ufe0f"
    )
    return visible.split(":", 1)[0].rstrip(" .")


def _reject_monitor_path(generation: Path | None, relative: Path) -> None:
    def reserved(path: Path) -> bool:
        return bool(path.parts) and _monitor_component(path.parts[0]) == _MONITOR_FILE

    if reserved(relative):
        raise ValueError("Ordinary path conflicts with the reserved Monitor artifact")
    if generation is not None:
        root = generation.resolve()
        resolved = (generation / relative).resolve()
        try:
            mapped = resolved.relative_to(root)
        except ValueError:
            if any(_monitor_component(part) == _MONITOR_FILE for part in resolved.parts):
                raise ValueError("Ordinary path aliases the reserved Monitor artifact") from None
            return
        if reserved(mapped):
            raise ValueError("Ordinary path aliases the reserved Monitor artifact")


@contextmanager
def _open_ordinary_artifact(generation: Path, relative: Path) -> Iterator[BinaryIO]:
    generation = generation.resolve()
    _reject_monitor_path(generation, relative)
    path = generation / relative
    if not path.is_file():
        raise FileNotFoundError(f"Dataset generation artifact is not a regular file: {relative}")
    with path.open("rb") as handle:
        try:
            reserved = (generation / _MONITOR_FILE).lstat()
        except FileNotFoundError:
            reserved = None
        if reserved is not None and stat.S_ISREG(reserved.st_mode) and os.path.samestat(
            os.fstat(handle.fileno()), reserved,
        ):
            raise ValueError("Ordinary path aliases the reserved Monitor artifact")
        yield handle


def _guard_local_monitor_dataset(name: str) -> None:
    # Staging and legacy reads replace a suffix; verified reads append it.
    for suffix in (".jsonl", ".parquet"):
        _reject_monitor_path(None, Path(name).with_suffix(suffix))
        _reject_monitor_path(None, Path(f"{name}{suffix}"))


def _is_remote_root(root: object) -> bool:
    return is_onelake_uri(root)


def validate_source_run_bindings(
    connection_ids: Iterable[str],
    source_run_ids: Mapping[str, str] | None,
    source_manifest_hashes: Mapping[str, str] | None = None,
) -> None:
    """Validate connection-scoped source run and optional manifest bindings."""
    if source_run_ids is None:
        if source_manifest_hashes is not None:
            raise ValueError("source run manifest hashes require source run bindings")
        return
    selected = tuple(connection_ids)
    if (
        len(set(selected)) != len(selected)
        or set(source_run_ids) != set(selected)
        or any(
            not isinstance(run_id, str)
            or not run_id.strip()
            or run_id != run_id.strip()
            for run_id in source_run_ids.values()
        )
    ):
        raise ValueError("source run bindings must match the selected connections")
    if source_manifest_hashes is not None and (
        set(source_manifest_hashes) != set(selected)
        or any(
            not isinstance(value, str)
            or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)
            for value in source_manifest_hashes.values()
        )
    ):
        raise ValueError("source run manifest hashes must match the selected connections")


def source_run_binding(manifest: object) -> tuple[str, str]:
    """Extract a canonical run ID and manifest integrity hash from a source result."""
    if not isinstance(manifest, Mapping):
        raise TypeError("source generation manifest is invalid")
    run_id = manifest.get("runId")
    if not isinstance(run_id, str) or not run_id or run_id != run_id.strip():
        raise ValueError("source generation identity is invalid")
    _safe_generation_id(run_id)
    integrity = _required_sha256(
        manifest.get("integrityHash"),
        field="source generation manifest integrity hash",
    )
    return run_id, integrity


@dataclass(frozen=True)
class GenerationPointer:
    """Authoritative pointer metadata guarded by one storage ETag."""

    active_generation: str
    prior_generation: str | None
    source_generation: str
    owner_id: str
    fence: int
    compatibility_alias_version: str = _COMPATIBILITY_ALIAS_VERSION

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> GenerationPointer:
        active = str(
            payload.get("active_generation") or payload.get("generation") or ""
        ).strip()
        source = str(
            payload.get("source_generation")
            or payload.get("sourceGeneration")
            or ""
        ).strip()
        owner = str(payload.get("owner_id") or "").strip()
        fence = int(payload.get("fence") or 0)
        if not active or not source or not owner or fence < 1:
            raise ValueError("generation pointer is incomplete")
        prior = str(
            payload.get("prior_generation")
            or payload.get("previous_generation")
            or ""
        ).strip()
        alias_version = str(
            payload.get("compatibility_alias_version")
            or _COMPATIBILITY_ALIAS_VERSION
        ).strip()
        if alias_version != _COMPATIBILITY_ALIAS_VERSION:
            raise ValueError("generation pointer compatibility alias is unsupported")
        return cls(
            active_generation=active,
            prior_generation=prior or None,
            source_generation=source,
            owner_id=owner,
            fence=fence,
            compatibility_alias_version=alias_version,
        )

    def to_payload(self) -> dict[str, Any]:
        # ``generation`` and ``previous_generation`` are compatibility aliases
        # consumed by the existing DatasetStore and GenerationResolver paths.
        return {
            "generation": self.active_generation,
            "active_generation": self.active_generation,
            "previous_generation": self.prior_generation,
            "prior_generation": self.prior_generation,
            "source_generation": self.source_generation,
            "owner_id": self.owner_id,
            "fence": self.fence,
            "compatibility_alias_version": self.compatibility_alias_version,
        }


@dataclass(frozen=True)
class GenerationPointerSnapshot:
    pointer: GenerationPointer | None
    etag: str | None


@dataclass
class _GuardedPublication:
    documents: OneLakeDocumentStore
    snapshots: dict[str, DocumentSnapshot]
    leases: dict[str, RunLock]
    assert_held: Callable[[], None]
    pointer_existed: bool


@dataclass(frozen=True)
class GenerationPointerConditions:
    """Every predecessor fact a conditional pointer transition must match."""

    etag: str | None
    owner_id: str | None
    fence: int
    source_generation: str | None
    active_generation: str | None

    @classmethod
    def initial(cls) -> GenerationPointerConditions:
        return cls(
            etag=None,
            owner_id=None,
            fence=0,
            source_generation=None,
            active_generation=None,
        )

    @classmethod
    def from_snapshot(
        cls,
        snapshot: GenerationPointerSnapshot,
    ) -> GenerationPointerConditions:
        if snapshot.pointer is None:
            return cls.initial()
        return cls(
            etag=snapshot.etag,
            owner_id=snapshot.pointer.owner_id,
            fence=snapshot.pointer.fence,
            source_generation=snapshot.pointer.source_generation,
            active_generation=snapshot.pointer.active_generation,
        )


class StagedGenerationReader:
    """Narrow exact staged reads; borrows its document store, never publishes."""

    def __init__(self, documents: OneLakeDocumentStore) -> None:
        self._documents = documents

    def read_stage_authorization(
        self,
        *,
        target_generation_id: str,
        owner_id: str,
        fence: int,
    ) -> dict[str, Any]:
        """Read the exact immutable authorization for one fenced stage attempt."""
        generation = _safe_generation_id(target_generation_id)
        owner_hash = hashlib.sha256(owner_id.encode()).hexdigest()[:16]
        snapshot = self._documents.read_snapshot(
            f"generations/{generation}/stage-authorization-{fence}-{owner_hash}.json"
        )
        if not snapshot.exists:
            raise FileNotFoundError(f"generation {generation} has no stage authorization")
        return snapshot.payload

    def read_generation(self, generation_id: str) -> dict[str, Any]:
        generation = _safe_generation_id(generation_id)
        base = f"generations/{generation}"

        def required(name: str) -> dict[str, Any]:
            snapshot = self._documents.read_snapshot(f"{base}/{name}.json")
            if not snapshot.exists:
                raise FileNotFoundError(
                    f"generation {generation} missing {name}.json"
                )
            return snapshot.payload

        entities = required("entities").get("records")
        relationships = required("relationships").get("records")
        if not isinstance(entities, list) or not isinstance(relationships, list):
            raise TypeError(f"generation {generation} record artifacts are invalid")
        receipt = self._documents.read_snapshot(f"{base}/audit-result.json")
        intent = self._documents.read_snapshot(f"{base}/audit-intent.json")
        return {
            "manifest": required("manifest"),
            "entities": entities,
            "relationships": relationships,
            "lineage": required("lineage"),
            "validation": required("validation"),
            "compatibility": required("compatibility"),
            "audit": (
                receipt.payload
                if receipt.exists
                else intent.payload if intent.exists else None
            ),
        }


class AuthoritativeDatasetPublisher:
    """Publisher-identity-only access to consequential generation primitives."""

    def __init__(
        self,
        store: DatasetStore,
        documents: OneLakeDocumentStore,
        *,
        publisher_identity: str,
    ) -> None:
        self._store = store
        self._documents = documents
        self.publisher_identity = publisher_identity

    @property
    def document_root(self) -> Path | str:
        """Return the dataset root owning the publication controls."""
        return self._store.document_root

    def read_pointer(self, *, max_bytes: int | None = None) -> GenerationPointerSnapshot:
        """Read the active pointer, optionally bounding its raw JSON bytes."""
        snapshot = (
            self._documents.read_snapshot(_POINTER_NAME)
            if max_bytes is None
            else self._documents.read_snapshot(_POINTER_NAME, max_bytes=max_bytes)
        )
        pointer = (
            GenerationPointer.from_payload(snapshot.payload)
            if snapshot.etag is not None
            else None
        )
        return GenerationPointerSnapshot(pointer=pointer, etag=snapshot.etag)

    def assert_pointer_conditions(
        self,
        conditions: GenerationPointerConditions,
    ) -> GenerationPointerSnapshot:
        current = self.read_pointer()
        if not _pointer_matches(current, conditions):
            raise DocumentConflictError(
                "active pointer owner, fence, source, generation, or ETag changed"
            )
        return current

    def generation_exists(self, generation_id: str) -> bool:
        generation = _safe_generation_id(generation_id)
        return self._documents.read_snapshot(
            f"generations/{generation}/manifest.json"
        ).exists

    def stage_generation(
        self,
        generation_id: str,
        *,
        manifest: dict[str, Any],
        entities: list[dict[str, Any]],
        relationships: list[dict[str, Any]],
        lineage: dict[str, Any],
        validation: dict[str, Any],
        compatibility: dict[str, Any],
    ) -> None:
        """Create one complete immutable generation, publishing its manifest last."""

        generation = _safe_generation_id(generation_id)
        if self.generation_exists(generation):
            raise DocumentConflictError(
                f"generation {generation} is immutable and already exists"
            )
        base = f"generations/{generation}"
        artifacts = (
            ("entities.json", {"records": entities}),
            ("relationships.json", {"records": relationships}),
            ("lineage.json", lineage),
            ("validation.json", validation),
            ("compatibility.json", compatibility),
        )
        for name, payload in artifacts:
            self._documents.create_only(f"{base}/{name}", payload)
        self._documents.create_text_only(
            f"{base}/ontology_entities.jsonl",
            _json_lines(entities),
        )
        self._documents.create_text_only(
            f"{base}/ontology_relationships.jsonl",
            _json_lines(relationships),
        )
        # The manifest is the completeness marker and is deliberately last.
        self._documents.create_only(f"{base}/manifest.json", manifest)

    def persist_generation_audit(
        self,
        generation_id: str,
        audit: dict[str, Any],
    ) -> None:
        generation = _safe_generation_id(generation_id)
        if not self.generation_exists(generation):
            raise FileNotFoundError(f"generation {generation} is not complete")
        self._documents.create_only(
            f"generations/{generation}/audit-intent.json",
            audit,
        )

    def persist_generation_receipt(
        self,
        generation_id: str,
        receipt: dict[str, Any],
    ) -> None:
        generation = _safe_generation_id(generation_id)
        self._documents.create_only(
            f"generations/{generation}/audit-result.json",
            receipt,
        )

    def persist_stage_authorization(
        self,
        *,
        target_generation_id: str,
        owner_id: str,
        fence: int,
        audit: dict[str, Any],
    ) -> None:
        """Create an immutable authorization record distinct from recovery audits."""
        generation = _safe_generation_id(target_generation_id)
        if not self.generation_exists(generation):
            raise FileNotFoundError(f"generation {generation} is not complete")
        owner_hash = hashlib.sha256(owner_id.encode()).hexdigest()[:16]
        self._documents.create_only(
            f"generations/{generation}/stage-authorization-{fence}-{owner_hash}.json",
            audit,
        )

    def read_stage_authorization(
        self,
        *,
        target_generation_id: str,
        owner_id: str,
        fence: int,
    ) -> dict[str, Any]:
        """Read the exact immutable authorization for one fenced stage attempt."""
        generation = _safe_generation_id(target_generation_id)
        owner_hash = hashlib.sha256(owner_id.encode()).hexdigest()[:16]
        snapshot = self._documents.read_snapshot(
            f"generations/{generation}/stage-authorization-{fence}-{owner_hash}.json"
        )
        if not snapshot.exists:
            raise FileNotFoundError(f"generation {generation} has no stage authorization")
        return snapshot.payload

    def persist_rollback_audit(
        self,
        *,
        target_generation_id: str,
        owner_id: str,
        fence: int,
        audit: dict[str, Any],
    ) -> None:
        generation = _safe_generation_id(target_generation_id)
        owner_hash = hashlib.sha256(owner_id.encode()).hexdigest()[:16]
        self._documents.create_only(
            f"publication-audits/rollback-{fence}-{owner_hash}-{generation}.json",
            audit,
        )

    def read_generation(
        self, generation_id: str, *, max_artifact_bytes: int | None = None
    ) -> dict[str, Any]:
        """Read a staged generation, optionally bounding each JSON artifact."""
        generation = _safe_generation_id(generation_id)
        base = f"generations/{generation}"

        def snapshot(name: str):
            path = f"{base}/{name}.json"
            if max_artifact_bytes is None:
                return self._documents.read_snapshot(path)
            return self._documents.read_snapshot(path, max_bytes=max_artifact_bytes)

        def required(name: str) -> dict[str, Any]:
            result = snapshot(name)
            if not result.exists:
                raise FileNotFoundError(
                    f"generation {generation} missing {name}.json"
                )
            return result.payload

        entities = required("entities").get("records")
        relationships = required("relationships").get("records")
        if not isinstance(entities, list) or not isinstance(relationships, list):
            raise TypeError(f"generation {generation} record artifacts are invalid")
        receipt = snapshot("audit-result")
        intent = snapshot("audit-intent")
        return {
            "manifest": required("manifest"),
            "entities": entities,
            "relationships": relationships,
            "lineage": required("lineage"),
            "validation": required("validation"),
            "compatibility": required("compatibility"),
            "audit": (
                receipt.payload
                if receipt.exists
                else intent.payload if intent.exists else None
            ),
        }

    def conditional_promote(
        self,
        *,
        generation_id: str,
        source_generation: str,
        owner_id: str,
        fence: int,
        conditions: GenerationPointerConditions,
        destination_lease_id: str | None = None,
    ) -> GenerationPointerSnapshot:
        """Promote using the observed pointer ETag and, when supplied, its lease."""
        generation = _safe_generation_id(generation_id)
        source = str(source_generation).strip()
        owner = str(owner_id).strip()
        if not source or not owner or fence < 1:
            raise ValueError("source generation, owner, and positive fence are required")

        current = self.assert_pointer_conditions(conditions)
        if current.pointer is not None and fence <= current.pointer.fence:
            raise DocumentConflictError("promotion fence is not monotonic")

        pointer = GenerationPointer(
            active_generation=generation,
            prior_generation=(
                current.pointer.active_generation if current.pointer else None
            ),
            source_generation=source,
            owner_id=owner,
            fence=fence,
        )
        if current.etag is None:
            if destination_lease_id is not None:
                raise DocumentConflictError("cannot lease a pointer that does not exist")
            written = self._documents.create_only(_POINTER_NAME, pointer.to_payload())
        else:
            written = self._documents.replace_if_match(
                _POINTER_NAME,
                pointer.to_payload(),
                expected_etag=current.etag,
                **(
                    {"destination_lease_id": destination_lease_id}
                    if destination_lease_id is not None else {}
                ),
            )
        return GenerationPointerSnapshot(pointer=pointer, etag=written.etag)


@dataclass
class _SourceReadBudget:
    remaining: int


@dataclass(frozen=True)
class _VerifiedMonitorOrdinaryPin:
    generation: Path
    directory_identity: tuple[int, int]
    manifest_digest: str
    full_manifest_digest: str
    consumer_role: str
    fact_index: _MonitorFactIndex | None


class DatasetStore:
    """Publishes complete immutable generations and atomically switches `current`.

    Local roots (the default, and the only mode used by existing tests/CLI)
    behave exactly as before: `current` is a real directory symlink swapped
    atomically on publish. OneLake roots (``abfss://...@onelake.dfs.fabric
    .microsoft.com/...``) don't support symlinks, so those are instead backed
    by an ``fsspec`` filesystem and a small atomic JSON pointer file
    (``current.json``) naming the active generation.
    """

    def __init__(self, root: Path | str, retain_raw_queries: bool = False) -> None:
        self.retain_raw_queries = retain_raw_queries
        self._document_root = root
        self._guarded_publication: _GuardedPublication | None = None
        self.is_remote = _is_remote_root(root)
        if self.is_remote:
            from .fs import resolve_fs

            self.uri_root = str(root).rstrip("/")
            self.fs, resolved_root = resolve_fs(str(root))
            self.root = resolved_root
            self.generations = f"{resolved_root}/generations"
            self.uri_generations = f"{self.uri_root}/generations"
            # Not created here: constructing a store must stay a local
            # operation (callers build one before any network is reachable,
            # and tests swap `fs` in afterwards). Generation directories are
            # created implicitly by the writes in `_write_generation`.
            self.current = f"{resolved_root}/current"
            self.pointer_path = f"{resolved_root}/{_POINTER_NAME}"
            self.hash_path = f"{resolved_root}/state/dataset_hashes.json"
            return

        self.root = Path(root)
        _secure_mkdir(self.root)
        self.generations = self.root / "generations"
        _secure_mkdir(self.generations)
        self.current = self.root / "current"
        self.pointer_path = self.root / _POINTER_NAME
        self.hash_path = self.root / "state" / "dataset_hashes.json"

    @property
    def document_root(self) -> Path | str:
        """Return the configured root used to open this dataset store."""
        return self._document_root

    def authoritative_publisher(
        self,
        *,
        publisher_identity: str,
        approved_publisher_identity: str,
    ) -> AuthoritativeDatasetPublisher:
        """Open ontology publication controls for the approved identity only."""

        identity = str(publisher_identity).strip()
        approved = str(approved_publisher_identity).strip()
        if not identity or not approved or identity != approved:
            raise PermissionError("only the approved publisher identity may publish")
        return AuthoritativeDatasetPublisher(
            self,
            OneLakeDocumentStore(self._document_root),
            publisher_identity=identity,
        )

    def publish(
        self,
        datasets: dict[str, list[dict]],
        query_results: dict[str, list[dict]],
        run_metadata: dict[str, Any],
        *,
        ontology: dict[str, Any] | None = None,
        assert_lock_held: Callable[[], None] | None = None,
        monitor_lineage: MonitorLineagePublication | None = None,
    ) -> dict[str, Any]:
        """Publish a generation, checking any caller lease before active writes."""
        guarded = self._guarded_publication
        if guarded is not None:
            def assert_all_held() -> None:
                guarded.assert_held()
                if assert_lock_held is not None:
                    assert_lock_held()

            return self._publish(
                datasets, query_results, run_metadata,
                ontology=ontology,
                assert_lock_held=assert_all_held,
                guarded_documents=guarded.documents,
                guarded_snapshots=guarded.snapshots,
                guarded_leases=guarded.leases,
            )
        if self.is_remote and assert_lock_held is not None:
            with self.fenced(assert_lock_held):
                # Bypass subclass overrides that reshape publish() arguments.
                return DatasetStore.publish(
                    self,
                    datasets, query_results, run_metadata,
                    ontology=ontology, assert_lock_held=assert_lock_held,
                )
        return self._publish(
            datasets, query_results, run_metadata,
            ontology=ontology, assert_lock_held=assert_lock_held,
            monitor_lineage=monitor_lineage if assert_lock_held is not None and not self.is_remote else None,
        )

    @contextmanager
    def fenced(self, assert_lock_held: Callable[[], None]) -> Iterator[None]:
        """Fence remote source pointers across a read-modify-write run."""
        if not self.is_remote:
            yield
            return
        if self._guarded_publication is not None:
            raise RuntimeError("Dataset store already has a guarded publication")
        documents = OneLakeDocumentStore(self._document_root)
        names = (_POINTER_NAME, "state/dataset_hashes.json")
        leases: dict[str, RunLock] = {}
        guards: list[RunLock | RenewableLeaseGuard] = []
        snapshots: dict[str, DocumentSnapshot] = {}
        pointer_existed = True
        with ExitStack() as stack:
            for name in names:
                assert_lock_held()
                snapshot = documents.read_snapshot(name)
                if not snapshot.exists:
                    self.fs.makedirs(f"{self.root}/{name}".rsplit("/", 1)[0], exist_ok=True)
                    try:
                        documents.create_only(name, {}, before_commit=assert_lock_held)
                        if name == _POINTER_NAME:
                            pointer_existed = False
                    except DocumentConflictError:
                        if not documents.read_snapshot(name).exists:
                            raise
                lock = RunLock(self._document_root, lock_document=name, create_if_missing=False)
                guards.append(stack.enter_context(renewing_run_lock(lock)))
                leases[name] = lock
                assert_lock_held()
                snapshots[name] = documents.read_snapshot(name)

            def assert_all_held() -> None:
                assert_lock_held()
                for guard in guards:
                    guard.assert_held()
                assert_lock_held()

            self._guarded_publication = _GuardedPublication(
                documents, snapshots, leases, assert_all_held, pointer_existed,
            )
            try:
                yield
            finally:
                self._guarded_publication = None

    def pointer_existed_before_run(self) -> bool:
        """Report whether a remote pointer existed before lease initialization."""
        if self._guarded_publication is not None:
            return self._guarded_publication.pointer_existed
        if not self.is_remote:
            raise RuntimeError("Remote pointer state requested for a local store")
        return self.fs.exists(self.pointer_path)

    def _publish(
        self,
        datasets: dict[str, list[dict]],
        query_results: dict[str, list[dict]],
        run_metadata: dict[str, Any],
        *,
        ontology: dict[str, Any] | None,
        assert_lock_held: Callable[[], None] | None,
        guarded_documents: OneLakeDocumentStore | None = None,
        guarded_snapshots: dict[str, DocumentSnapshot] | None = None,
        guarded_leases: dict[str, RunLock] | None = None,
        monitor_lineage: MonitorLineagePublication | None = None,
    ) -> dict[str, Any]:
        if assert_lock_held is not None:
            assert_lock_held()
        if guarded_documents is not None and (
            guarded_snapshots is None or guarded_leases is None
        ):
            raise RuntimeError("Guarded publication requires snapshots and destination leases")
        datasets = dict(datasets)
        if self.retain_raw_queries:
            datasets.update(
                {f"queries/{name}": _sorted_rows(rows) for name, rows in sorted(query_results.items())}
            )
        _validate_dataset_names(datasets)
        if not self.is_remote:
            for name in datasets:
                _guard_local_monitor_dataset(name)
        _validate_source_partitions(datasets)
        if "sourceProvenance" in run_metadata:
            _validate_source_provenance(
                run_metadata,
                _required_unique_nonempty_strings(run_metadata, "sourceConnectionIds"),
                _required_nonempty_strings(run_metadata, "sourceRunIds"),
            )

        old_hashes = self._publication_hashes()
        new_hashes: dict[str, str] = dict(old_hashes)
        changed: list[str] = []
        details: dict[str, dict[str, Any]] = {}
        prepared: dict[str, list[dict]] = self._current_datasets(
            name for name in old_hashes if name != "ontology/ontology"
        )
        if not self.is_remote:
            for name in prepared:
                _guard_local_monitor_dataset(name)

        for name, rows in sorted(datasets.items()):
            stable_rows = _sorted_rows(rows)
            prepared[name] = stable_rows
            digest = _semantic_hash(stable_rows)
            new_hashes[name] = digest
            details[name] = {
                "rowCount": len(stable_rows),
                "contentHash": digest,
                "integrityHash": _canonical_hash(stable_rows),
            }
            if old_hashes.get(name) != digest:
                changed.append(name)

        active_ontology = self._current_ontology()
        if ontology is None:
            ontology = active_ontology or {}
        ontology_hash = _semantic_hash([ontology])
        new_hashes["ontology/ontology"] = ontology_hash
        details["ontology/ontology"] = {
            "rowCount": 1,
            "contentHash": ontology_hash,
            "integrityHash": _canonical_hash([ontology]),
        }
        if old_hashes.get("ontology/ontology") != ontology_hash:
            changed.append("ontology/ontology")
        for name, rows in prepared.items():
            details.setdefault(
                name,
                {
                    "rowCount": len(rows),
                    "contentHash": new_hashes.get(name, _semantic_hash(rows)),
                    "integrityHash": _canonical_hash(rows),
                },
            )

        overall = hashlib.sha256(json.dumps(new_hashes, sort_keys=True).encode()).hexdigest()
        manifest = {
            **run_metadata,
            "contentHash": overall,
            "changedDatasets": sorted(set(changed)),
            "datasets": details,
        }
        manifest["integrityHash"] = _manifest_integrity_hash(manifest)

        generation = self._write_generation(
            prepared, ontology, manifest, str(run_metadata.get("runId") or uuid.uuid4()),
            **({"monitor_lineage": monitor_lineage} if monitor_lineage is not None else {}),
        )
        if assert_lock_held is not None:
            assert_lock_held()
        if guarded_documents is not None:
            if guarded_snapshots is None or guarded_leases is None:
                raise RuntimeError("Guarded publication state is unavailable")
            guarded_snapshots[_POINTER_NAME] = guarded_documents.replace_if_match(
                _POINTER_NAME,
                {"generation": str(generation).rsplit("/", 1)[-1]},
                expected_etag=guarded_snapshots[_POINTER_NAME].etag,
                destination_lease_id=guarded_leases[_POINTER_NAME].lease_id,
                before_commit=assert_lock_held,
            )
        else:
            self._activate_generation(generation)
        if assert_lock_held is not None:
            assert_lock_held()
        if guarded_documents is not None:
            if guarded_snapshots is None or guarded_leases is None:
                raise RuntimeError("Guarded publication state is unavailable")
            name = "state/dataset_hashes.json"
            guarded_snapshots[name] = guarded_documents.replace_if_match(
                name,
                new_hashes,
                expected_etag=guarded_snapshots[name].etag,
                destination_lease_id=guarded_leases[name].lease_id,
                before_commit=assert_lock_held,
            )
        elif self.is_remote:
            self._write_atomic_remote(self.hash_path, json.dumps(new_hashes, indent=2, sort_keys=True) + "\n")
        else:
            _atomic_text(self.hash_path, json.dumps(new_hashes, indent=2, sort_keys=True) + "\n")
        if assert_lock_held is not None:
            assert_lock_held()
        self._cleanup_generations(keep=3)
        return manifest

    def _publication_hashes(self) -> dict[str, str]:
        generation = self.current_generation()
        if generation is None:
            guarded = self._guarded_publication
            if guarded is not None and guarded.snapshots[_POINTER_NAME].payload.get("generation"):
                raise FileNotFoundError("Active dataset generation is unavailable")
            return {}
        manifest = self._read_required_json_object(generation, "manifest.json")
        datasets = manifest.get("datasets")
        if not isinstance(datasets, Mapping) or not datasets:
            raise ValueError("Active dataset generation has an invalid manifest")
        if any(
            not isinstance(name, str) or not isinstance(details, Mapping)
            for name, details in datasets.items()
        ):
            raise ValueError("Active dataset generation has invalid dataset declarations")
        _validate_dataset_names({name: [] for name in datasets})
        hashes = {
            name: _required_sha256(details.get("contentHash"), field=f"Dataset hash: {name}")
            for name, details in datasets.items()
        }
        overall = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
        if manifest.get("contentHash") != overall:
            raise ValueError("Active dataset generation has an invalid content hash")
        return hashes

    def _current_datasets(self, names: Iterable[str]) -> dict[str, list[dict]]:
        return self.read_datasets(names)

    def _current_ontology(self) -> dict[str, Any] | None:
        if self.is_remote:
            generation = self.current_generation()
            if generation is None:
                return None
            path = f"{generation}/ontology/ontology.json"
            if not self.fs.exists(path):
                return None
            try:
                with self.fs.open(path, "rt") as handle:
                    payload = json.loads(handle.read())
            except (OSError, json.JSONDecodeError):
                return None
            return payload if isinstance(payload, dict) else None

        generation = self.current_generation()
        if generation is None:
            return None
        try:
            with _open_ordinary_artifact(Path(generation), Path("ontology/ontology.json")) as handle:
                payload = json.loads(handle.read().decode("utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def read_dataset(self, name: str) -> list[dict]:
        """Read one dataset from the active immutable generation."""
        return self.read_datasets((name,))[name]

    def read_datasets(
        self,
        names: Iterable[str],
        *,
        generation: Path | str | None = None,
    ) -> dict[str, list[dict]]:
        """Read datasets from one pinned immutable generation.

        Resolving ``current.json`` once prevents a concurrent publisher from
        mixing rows from different generations during a multi-dataset read.
        Callers that already own an immutable generation may pass it directly.
        """
        selected = sorted(set(names))
        resolved_generation = generation or self.current_generation()
        return {
            name: self._read_dataset_from_generation(name, resolved_generation)
            for name in selected
        }

    def _read_dataset_from_generation(
        self,
        name: str,
        generation: Path | str | None,
    ) -> list[dict]:
        if not self.is_remote:
            _guard_local_monitor_dataset(name)
        if generation is None:
            return []
        if self.is_remote:
            path = f"{generation}/{name}.jsonl"
            if not self.fs.exists(path):
                return []
            with self.fs.open(path, "rt") as handle:
                return [json.loads(line) for line in handle.read().splitlines() if line.strip()]

        mapped = Path(name).with_suffix(".jsonl")
        try:
            with _open_ordinary_artifact(Path(generation), mapped) as handle:
                return [json.loads(line) for line in handle.read().decode("utf-8").splitlines() if line.strip()]
        except FileNotFoundError:
            return []

    def generation_path(self, generation_id: str) -> Path | str | None:
        """Resolve an immutable generation ID without consulting `current`."""
        name = _safe_generation_id(generation_id)
        candidate: Path | str
        if self.is_remote:
            candidate = f"{self.generations}/{name}"
            return candidate if self.fs.exists(candidate) else None
        candidate = self.generations / name
        if candidate.exists():
            return candidate
        if sys.platform != "win32":
            return None

        # Windows activation moves the selected directory to ``current``
        # instead of creating a symlink. Match by the immutable manifest run
        # ID, including prior generations renamed to ``legacy-*``.
        candidates = [self.current]
        if self.generations.exists():
            candidates.extend(
                path for path in self.generations.iterdir() if path.is_dir()
            )
        for path in candidates:
            manifest_path = path / "manifest.json"
            if not manifest_path.is_file():
                continue
            try:
                with _open_ordinary_artifact(path, Path("manifest.json")) as handle:
                    manifest = json.loads(handle.read().decode("utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(manifest, dict) and str(manifest.get("runId") or "") == name:
                return path
        return None

    def verify_generation(self, generation_id: str) -> dict[str, Any]:
        """Verify all artifacts in a retained generation and return its manifest."""
        return self.read_verified_generation(generation_id)[0]

    def read_verified_generation(
        self,
        generation_id: str,
        *,
        required_datasets: Iterable[str] | None = None,
        optional_datasets: Iterable[str] = (),
        max_total_bytes: int | None = None,
        expected_run_id: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
        """Verify a generation, optionally bounding total raw source bytes.

        Bounded reads use the canonical path or Windows' active ``current``
        alias; they never enumerate legacy aliases as an unbounded fallback.
        """
        name = _safe_generation_id(generation_id)
        budget = None
        if max_total_bytes is None:
            generation = self.generation_path(name)
            if generation is None:
                raise FileNotFoundError(f"Requested dataset generation does not exist: {name}")
        else:
            if type(max_total_bytes) is not int or not 0 < max_total_bytes < sys.maxsize:
                raise ValueError("Source byte limit must be a positive integer")
            budget = _SourceReadBudget(max_total_bytes)
            if self.is_remote:
                if not callable(getattr(self.fs, "read_bounded_bytes", None)):
                    raise BoundedReadUnsupportedError(
                        "Dataset filesystem does not support bounded reads"
                    )
                generation = f"{self.generations}/{name}"
            else:
                generation = Path(self.generations) / name
                if sys.platform == "win32" and not generation.is_dir():
                    generation = Path(self.current)
        if not self.is_remote:
            Path(generation).resolve(strict=True).relative_to(
                Path(self.root).resolve(strict=True)
            )
        manifest = self._read_required_json_object(
            generation, "manifest.json", budget=budget
        )
        if manifest.get("status") != "completed":
            raise ValueError("Dataset generation is not completed")
        if manifest.get("runId") != (name if expected_run_id is None else expected_run_id):
            raise ValueError("Dataset generation manifest does not match requested ID")
        declared = manifest.get("datasets")
        if not isinstance(declared, Mapping) or not declared:
            raise TypeError("Dataset generation manifest datasets are invalid")
        _validate_dataset_names({str(key): [] for key in declared})
        if required_datasets is None and "ontology/ontology" not in declared:
            raise ValueError("Dataset generation ontology declaration is missing")
        required = set(declared) if required_datasets is None else set(required_datasets)
        _validate_dataset_names({key: [] for key in required})
        optional = set(optional_datasets)
        _validate_dataset_names({key: [] for key in optional})
        if not required.issubset(declared):
            raise ValueError(
                "Dataset generation required declarations are missing: "
                + ",".join(sorted(required - set(declared)))
            )
        required.update(optional.intersection(declared))

        declared_hashes: dict[str, str] = {}
        for dataset_name, details in declared.items():
            if not isinstance(dataset_name, str) or not isinstance(details, Mapping):
                raise TypeError("Dataset generation declaration is invalid")
            _, content_hash, _ = _declared_artifact_integrity(
                details, artifact_name=dataset_name
            )
            declared_hashes[dataset_name] = content_hash
        expected_overall = hashlib.sha256(
            json.dumps(declared_hashes, sort_keys=True).encode()
        ).hexdigest()
        if manifest.get("contentHash") != expected_overall:
            raise ValueError("Dataset generation overall hash mismatch")
        expected_integrity = _required_sha256(
            manifest.get("integrityHash"),
            field="Dataset generation overall integrity hash",
        )
        if _manifest_integrity_hash(manifest) != expected_integrity:
            raise ValueError("Dataset generation overall integrity hash mismatch")

        rows_by_dataset: dict[str, list[dict[str, Any]]] = {}
        for dataset_name in sorted(required):
            expected_count, expected_hash, expected_integrity = (
                _declared_artifact_integrity(
                    declared[dataset_name], artifact_name=dataset_name
                )
            )
            if dataset_name == "ontology/ontology":
                rows = [
                    self._read_required_json_object(
                        generation, "ontology/ontology.json", budget=budget
                    )
                ]
            else:
                rows = self._read_required_jsonl(
                    generation, f"{dataset_name}.jsonl", budget=budget
                )
            if len(rows) != expected_count:
                raise ValueError(
                    f"Dataset generation artifact row count mismatch: {dataset_name}"
                )
            if _canonical_hash(rows) != expected_integrity:
                raise ValueError(
                    f"Dataset generation artifact integrity hash mismatch: {dataset_name}"
                )
            if _semantic_hash(_sorted_rows(rows)) != expected_hash:
                raise ValueError(
                    f"Dataset generation artifact hash mismatch: {dataset_name}"
                )
            rows_by_dataset[dataset_name] = rows
        return manifest, rows_by_dataset

    @property
    def supports_local_monitor_lineage(self) -> bool:
        return (
            not self.is_remote and sys.platform != "win32"
            and all(hasattr(os, flag) for flag in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK"))
            and os.open in os.supports_dir_fd and os.listdir in os.supports_fd
        )

    def verify_monitor_ordinary_pin(
        self,
        generation_id: str,
        *,
        owner_root: Path,
        consumer_role: str = "activation_input",
        required_datasets: Iterable[str] | None = None,
        max_total_bytes: int = 128 * 1024 * 1024,
    ) -> tuple[_VerifiedMonitorOrdinaryPin, dict[str, Any], dict[str, list[dict[str, Any]]]]:
        """Verify ordinary artifacts, reserving room for the separate private read."""
        if not self.supports_local_monitor_lineage:
            raise ValueError("Monitor proof requires a supported local pinned opener")
        limit = _MONITOR_LIMITS.get(consumer_role)
        name = _safe_generation_id(generation_id)
        generation = self._monitor_location(owner_root, name)
        if generation is None or not generation.is_dir() or limit is None:
            raise ValueError("Monitor proof requires an exact local generation")
        selected = None if required_datasets is None else _MONITOR_FACT_DATASETS.union(required_datasets)
        before = generation.stat()
        manifest, rows = self.read_verified_generation(
            name, required_datasets=selected, optional_datasets=("entities/VirtualMachine", "entities/ArcServer"),
            max_total_bytes=max_total_bytes - limit,
        )
        if not os.path.samestat(before, generation.stat()):
            raise ValueError("Monitor proof generation changed during ordinary verification")
        pin = _VerifiedMonitorOrdinaryPin(
            generation, (before.st_dev, before.st_ino), manifest["integrityHash"],
            _canonical_hash(manifest), consumer_role,
            _monitor_fact_index(rows, manifest) if consumer_role == "activation_input" else None,
        )
        return pin, manifest, rows

    def read_monitor_lineage(
        self,
        generation_id: str,
        *,
        owner_root: Path,
        ordinary_manifest: Mapping[str, Any],
        consumer_role: str = "activation_input",
        verified_pin: _VerifiedMonitorOrdinaryPin | None = None,
    ) -> dict[str, Any] | None:
        """Read a separate bounded proof only from a verified exact local cut."""
        limit = _MONITOR_LIMITS.get(consumer_role)
        if not self.supports_local_monitor_lineage or limit is None or not isinstance(owner_root, Path):
            return None
        try:
            name = _safe_generation_id(generation_id)
            generation = self._monitor_location(owner_root, name)
            if (
                generation is None or not generation.is_dir()
                or ordinary_manifest.get("runId") != name
            ):
                return None
            if verified_pin is None:
                # A manifest mapping alone is not evidence that the ordinary
                # cut was verified. Non-integrated local readers verify it here.
                verified_pin, manifest, _ = self.verify_monitor_ordinary_pin(
                    name, owner_root=owner_root, consumer_role=consumer_role,
                )
                if manifest != ordinary_manifest:
                    return None
            if (
                type(verified_pin) is not _VerifiedMonitorOrdinaryPin
                or verified_pin.generation != generation or verified_pin.consumer_role != consumer_role
                or verified_pin.manifest_digest != ordinary_manifest.get("integrityHash")
                or verified_pin.full_manifest_digest != _canonical_hash(dict(ordinary_manifest))
            ):
                return None
            expected = {
                "schema_version": _MONITOR_SCHEMA,
                "kind": "monitor_lineage",
                "owner_run_id": name,
                "owner_root": str(owner_root),
                "consumer_role": consumer_role,
                "ordinary_manifest_digest": verified_pin.manifest_digest,
            }
            # Open relative to the pinned directory, never via current or a supplied filename.
            parent_fd = os.open(generation, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                parent = os.fstat(parent_fd)
                if (parent.st_dev, parent.st_ino) != verified_pin.directory_identity:
                    return None
                if _MONITOR_FILE not in os.listdir(parent_fd):
                    return None  # Case-insensitive aliases are not the reserved declaration.
                fd = os.open(_MONITOR_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
                with os.fdopen(fd, "rb") as handle:
                    info = os.fstat(handle.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
                        return None
                    wire = handle.read(limit + 1)
            finally:
                os.close(parent_fd)
            if len(wire) > limit:
                return None
            envelope = json.loads(wire.decode("utf-8"), object_pairs_hook=_unique_monitor_members)
            if not isinstance(envelope, dict) or set(envelope) != {"declaration", "body"}:
                return None
            declaration, body = envelope["declaration"], envelope["body"]
            if not isinstance(declaration, dict) or set(declaration) != _MONITOR_DECLARATION_FIELDS:
                return None
            if (
                any(declaration[key] != value for key, value in expected.items())
                or not _monitor_body_shape(body, consumer_role, ordinary_manifest)
                or (consumer_role == "activation_input" and not _monitor_facts_match(body, verified_pin.fact_index))
            ):
                return None
            if declaration["integrity_digest"] != _canonical_hash({"declaration": expected, "body": body}):
                return None
            return envelope
        except (AttributeError, OSError, TypeError, ValueError, RuntimeError, OverflowError):
            return None

    def _monitor_location(self, owner_root: Path, name: str) -> Path | None:
        if self.is_remote or not isinstance(owner_root, Path) or not owner_root.is_absolute():
            return None
        directory = owner_root / "generations"
        generation = directory / name
        if (
            Path(self.root).resolve(strict=True) != owner_root
            or directory.resolve(strict=True) != directory
            or generation.resolve() != generation
            or (generation.exists() and name not in os.listdir(directory))
        ):
            return None
        return generation

    def verify_combined_activation_generation(
        self,
        generation_id: str,
    ) -> dict[str, Any]:
        """Verify one immutable combined activation generation.

        Activation replay callers use this before constructing any publication
        runtime. The activation-specific name prevents unrelated DatasetStore
        generations from inheriting the combined-snapshot provenance contract.
        Resolution is pinned to ``generations/<generation_id>`` and never
        consults the mutable current pointer.
        """
        name = _safe_generation_id(generation_id)
        generation = self.generation_path(name)
        if generation is None:
            raise FileNotFoundError(
                f"Requested dataset generation does not exist: {name}"
            )
        if not self.is_remote:
            Path(generation).resolve(strict=True).relative_to(
                Path(self.root).resolve(strict=True)
            )

        manifest = self._read_required_json_object(
            generation,
            "manifest.json",
        )
        if manifest.get("status") != "completed":
            raise ValueError("Dataset generation is not completed")
        if manifest.get("runId") != name:
            raise ValueError("Dataset generation manifest does not match requested ID")

        if manifest.get("queryVersion") != COMBINED_ACTIVATION_QUERY_VERSION:
            raise ValueError("Dataset generation query version is invalid")
        source_ids = _required_unique_nonempty_strings(
            manifest,
            "sourceConnectionIds",
        )
        source_run_ids = _required_nonempty_strings(
            manifest,
            "sourceRunIds",
        )
        if len(source_run_ids) != len(source_ids):
            raise ValueError(
                "Dataset generation source provenance cardinality is invalid"
            )
        _validate_source_provenance(manifest, source_ids, source_run_ids)

        declared = manifest.get("datasets")
        if not isinstance(declared, Mapping) or not declared:
            raise TypeError("Dataset generation manifest datasets are invalid")
        _validate_dataset_names({str(dataset_name): [] for dataset_name in declared})
        if "ontology/ontology" not in declared:
            raise ValueError("Dataset generation ontology declaration is missing")

        declared_hashes: dict[str, str] = {}
        for dataset_name, details in sorted(declared.items()):
            if not isinstance(dataset_name, str) or not isinstance(details, Mapping):
                raise TypeError("Dataset generation declaration is invalid")
            expected_count, expected_hash, expected_integrity_hash = (
                _declared_artifact_integrity(
                details,
                artifact_name=dataset_name,
            )
            )
            if dataset_name == "ontology/ontology":
                ontology = self._read_required_json_object(
                    generation,
                    "ontology/ontology.json",
                )
                rows = [ontology]
            else:
                rows = self._read_required_jsonl(
                    generation,
                    f"{dataset_name}.jsonl",
                )
            if len(rows) != expected_count:
                raise ValueError(
                    f"Dataset generation artifact row count mismatch: {dataset_name}"
                )
            actual_integrity_hash = _canonical_hash(rows)
            if actual_integrity_hash != expected_integrity_hash:
                raise ValueError(
                    "Dataset generation artifact integrity hash mismatch: "
                    f"{dataset_name}"
                )
            actual_hash = _semantic_hash(_sorted_rows(rows))
            if actual_hash != expected_hash:
                raise ValueError(
                    f"Dataset generation artifact hash mismatch: {dataset_name}"
                )
            declared_hashes[dataset_name] = expected_hash

        expected_overall = hashlib.sha256(
            json.dumps(declared_hashes, sort_keys=True).encode()
        ).hexdigest()
        if manifest.get("contentHash") != expected_overall:
            raise ValueError("Dataset generation overall hash mismatch")
        expected_integrity_hash = _required_sha256(
            manifest.get("integrityHash"),
            field="Dataset generation overall integrity hash",
        )
        if _manifest_integrity_hash(manifest) != expected_integrity_hash:
            raise ValueError("Dataset generation overall integrity hash mismatch")
        return manifest

    def _read_required_text(
        self,
        generation: Path | str,
        relative_path: str,
        *,
        budget: _SourceReadBudget | None = None,
    ) -> str:
        if budget is not None:
            if self.is_remote:
                path = f"{generation}/{relative_path}"
                read_bounded = getattr(self.fs, "read_bounded_bytes", None)
                if not callable(read_bounded):
                    raise BoundedReadUnsupportedError(
                        "Dataset filesystem does not support bounded reads"
                    )
                try:
                    body = read_bounded(path, max_bytes=budget.remaining)
                except FileNotFoundError as exc:
                    raise FileNotFoundError(
                        f"Dataset generation artifact is missing: {relative_path}"
                    ) from exc
            else:
                try:
                    with _open_ordinary_artifact(Path(generation), Path(relative_path)) as handle:
                        body = handle.read(budget.remaining + 1)
                except FileNotFoundError as exc:
                    raise FileNotFoundError(
                        f"Dataset generation artifact is missing: {relative_path}"
                    ) from exc
            if not isinstance(body, bytes):
                raise BoundedReadConflictError("Bounded source read returned invalid content")
            if len(body) > budget.remaining:
                raise BoundedReadLimitError("Source exceeds total byte limit")
            budget.remaining -= len(body)
            return body.decode("utf-8")

        if self.is_remote:
            path = f"{generation}/{relative_path}"
            if not self.fs.exists(path):
                raise FileNotFoundError(
                    f"Dataset generation artifact is missing: {relative_path}"
                )
            with self.fs.open(path, "rt") as handle:
                return handle.read()

        try:
            with _open_ordinary_artifact(Path(generation), Path(relative_path)) as handle:
                return handle.read().decode("utf-8")
        except FileNotFoundError as exc:
            raise FileNotFoundError(
                f"Dataset generation artifact is missing: {relative_path}"
            ) from exc

    def _read_required_json_object(
        self,
        generation: Path | str,
        relative_path: str,
        *,
        budget: _SourceReadBudget | None = None,
    ) -> dict[str, Any]:
        try:
            payload = json.loads(
                self._read_required_text(generation, relative_path, budget=budget)
            )
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Dataset generation artifact is invalid JSON: {relative_path}"
            ) from exc
        if not isinstance(payload, dict):
            raise TypeError(
                f"Dataset generation artifact is not an object: {relative_path}"
            )
        return payload

    def _read_required_jsonl(
        self,
        generation: Path | str,
        relative_path: str,
        *,
        budget: _SourceReadBudget | None = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for line_number, line in enumerate(
            self._read_required_text(
                generation, relative_path, budget=budget
            ).splitlines(),
            start=1,
        ):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    "Dataset generation artifact contains invalid JSONL: "
                    f"{relative_path}:{line_number}"
                ) from exc
            if not isinstance(row, dict):
                raise TypeError(
                    "Dataset generation artifact row is not an object: "
                    f"{relative_path}:{line_number}"
                )
            rows.append(row)
        return rows

    def current_generation(self) -> str | None:
        """Return the absolute path/URI of the active generation, or ``None``.

        Only meaningful (and only needed) for remote roots; local roots
        should follow ``self.current`` (the symlink) directly.
        """
        if not self.is_remote:
            pointer = Path(self.pointer_path)
            if pointer.exists():
                try:
                    payload = json.loads(pointer.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    return None
                name = str(
                    payload.get("active_generation")
                    or payload.get("generation")
                    or ""
                ).strip()
                if not name:
                    return None
                candidate = self.generations / _safe_generation_id(name)
                return str(candidate) if candidate.exists() else None
            if not self.current.exists():
                return None
            return str(self.current.resolve())

        if not self.fs.exists(self.pointer_path):
            return None
        try:
            with self.fs.open(self.pointer_path, "rt") as handle:
                pointer = json.loads(handle.read())
        except (OSError, json.JSONDecodeError):
            return None
        name = str(pointer.get("generation") or "").strip()
        if not name:
            return None
        return self.generation_path(name)

    def current_generation_uri(self) -> str | None:
        """Return the active generation as a URI suitable for external callers."""
        generation = self.current_generation()
        if generation is None:
            return None
        if not self.is_remote:
            return generation
        name = str(generation).rsplit("/", 1)[-1]
        return f"{self.uri_generations}/{name}"

    def _write_generation(
        self,
        datasets: dict[str, list[dict]],
        ontology: dict[str, Any],
        manifest: dict[str, Any],
        run_id: str,
        *,
        monitor_lineage: MonitorLineagePublication | None = None,
    ) -> Path | str:
        safe_run_id = "".join(character for character in run_id if character.isalnum() or character in "-_")
        final_name = safe_run_id or uuid.uuid4().hex

        if self.is_remote:
            if self.fs.exists(f"{self.generations}/{final_name}"):
                final_name = f"{final_name}-{uuid.uuid4().hex[:8]}"
            final = f"{self.generations}/{final_name}"
            try:
                for name, rows in datasets.items():
                    self._write_dataset(final, name, rows)
                self._write_atomic_remote(
                    f"{final}/ontology/ontology.json", json.dumps(ontology, indent=2, sort_keys=True) + "\n"
                )
                self._write_atomic_remote(
                    f"{final}/manifest.json", json.dumps(manifest, indent=2, sort_keys=True) + "\n"
                )
            except Exception:
                self.fs.rm(final, recursive=True)
                raise
            return final

        final = self.generations / final_name
        if final.exists():
            final = self.generations / f"{final.name}-{uuid.uuid4().hex[:8]}"
        private_wire = None
        if (
            type(monitor_lineage) is MonitorLineagePublication
            and self.supports_local_monitor_lineage
            and monitor_lineage.consumer_role in _MONITOR_LIMITS
            and manifest.get("status") == "completed"
            and final.name == manifest.get("runId")
            and self._monitor_location(monitor_lineage.owner_root, final.name) == final.absolute().resolve()
        ):
            private_wire = _monitor_wire(monitor_lineage, manifest, datasets)
        stage = self.generations / f".{final.name}.staging-{uuid.uuid4().hex}"
        _secure_mkdir(stage)
        try:
            for name, rows in datasets.items():
                self._write_dataset(stage, name, rows)
            ontology_path = stage / "ontology" / "ontology.json"
            _secure_mkdir(ontology_path.parent)
            _secure_text(ontology_path, json.dumps(ontology, indent=2, sort_keys=True) + "\n")
            _secure_text(stage / "manifest.json", json.dumps(manifest, indent=2, sort_keys=True) + "\n")
            if private_wire is not None:
                _secure_text(stage / _MONITOR_FILE, private_wire)
            stage.replace(final)
        except Exception:
            shutil.rmtree(stage, ignore_errors=True)
            raise
        return final

    def _write_dataset(self, generation: Path | str, name: str, rows: list[dict]) -> None:
        if self.is_remote:
            base = f"{generation}/{name}"
            self.fs.makedirs(base.rsplit("/", 1)[0], exist_ok=True)
            with self.fs.open(f"{base}.jsonl", "wt", streaming=True) as handle:
                _write_jsonl_rows(handle, rows)
            with self.fs.open(f"{base}.parquet", "wb", streaming=True) as handle:
                _write_parquet_rows(handle, rows)
            return

        base = generation / name
        _secure_mkdir(base.parent)
        _secure_jsonl(base.with_suffix(".jsonl"), rows)

        parquet_path = base.with_suffix(".parquet")
        temporary = parquet_path.with_name(f".{parquet_path.name}.{uuid.uuid4().hex}.tmp")
        _write_parquet_rows(temporary, rows)
        os.chmod(temporary, 0o600)
        temporary.replace(parquet_path)

    def _write_atomic_remote(self, path: str, content: str) -> None:
        """Write ``content`` to OneLake.

        OneLake/fsspec rename operations can fail for hierarchical-namespace
        paths under private-link policy. Remote generations are immutable and
        only become active after ``current.json`` is written, so direct writes
        preserve correctness without relying on server-side rename support.
        """
        parent = path.rsplit("/", 1)[0]
        self.fs.makedirs(parent, exist_ok=True)
        with self.fs.open(path, "wt") as handle:
            handle.write(content)

    def _activate_generation(self, generation: Path | str) -> None:
        if self.is_remote:
            name = str(generation).rsplit("/", 1)[-1]
            self._write_atomic_remote(self.pointer_path, json.dumps({"generation": name}, indent=2) + "\n")
            return

        if sys.platform == "win32":
            source = Path(generation)
            name = source.name
            temporary = self.root / f".current-{uuid.uuid4().hex}"
            backup = self.root / f".current-backup-{uuid.uuid4().hex}"

            def ignore_private(directory: str, names: list[str]) -> set[str]:
                if Path(directory) != source:
                    return set()
                return {entry for entry in names if _monitor_component(entry) == _MONITOR_FILE}

            shutil.copytree(source, temporary, ignore=ignore_private)
            previous_current_moved = False
            try:
                if self.current.exists():
                    self.current.replace(backup)
                    previous_current_moved = True
                temporary.replace(self.current)
                _atomic_text(
                    Path(self.pointer_path),
                    json.dumps({"generation": name}, indent=2) + "\n",
                )
            except Exception:
                if self.current.exists():
                    shutil.rmtree(self.current)
                if previous_current_moved and backup.exists():
                    backup.replace(self.current)
                raise
            finally:
                shutil.rmtree(temporary, ignore_errors=True)
            shutil.rmtree(backup, ignore_errors=True)
            return

        if self.current.exists() and not self.current.is_symlink():
            legacy = self.generations / f"legacy-{uuid.uuid4().hex}"
            self.current.replace(legacy)
        temporary = self.root / f".current-{uuid.uuid4().hex}"
        temporary.symlink_to(generation.relative_to(self.root), target_is_directory=True)
        os.replace(temporary, self.current)

    def _load_hashes(self) -> dict[str, str]:
        if self.is_remote:
            if not self.fs.exists(self.hash_path):
                return {}
            try:
                with self.fs.open(self.hash_path, "rt") as handle:
                    payload = json.loads(handle.read())
            except (OSError, json.JSONDecodeError):
                return {}
            return payload if isinstance(payload, dict) else {}

        if not self.hash_path.exists():
            return {}
        try:
            payload = json.loads(self.hash_path.read_text())
        except (OSError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _cleanup_generations(self, keep: int) -> None:
        if self.is_remote:
            # Remote generations are durable exact-replay inputs. Automatic
            # age/count cleanup races readers that have already verified and
            # pinned a generation, so retention is intentionally unbounded
            # until a separately governed retention operation is introduced.
            return

        if sys.platform == "win32":
            current_generation = self.current_generation()
            active = Path(current_generation) if current_generation else None
        else:
            active = self.current.resolve() if self.current.exists() else None
        generations = sorted(
            (path for path in self.generations.iterdir() if path.is_dir() and not path.name.startswith(".")),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        for path in generations:
            if path == active or path in generations[:keep]:
                continue
            shutil.rmtree(path, ignore_errors=True)


def _secure_mkdir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if sys.platform != "win32":
        path.chmod(0o700)


def _secure_text(path: Path, content: str) -> None:
    _secure_mkdir(path.parent)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def _secure_jsonl(path: Path, rows: list[dict]) -> None:
    _secure_mkdir(path.parent)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            _write_jsonl_rows(handle, rows)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _write_jsonl_rows(handle: Any, rows: list[dict]) -> None:
    for row in rows:
        json.dump(row, handle, sort_keys=True, separators=(",", ":"))
        handle.write("\n")


def _write_parquet_rows(destination: Any, rows: list[dict]) -> None:
    if not rows:
        pq.write_table(
            pa.table({"_empty": pa.array([], type=pa.string())}),
            destination,
            compression="zstd",
        )
        return

    schemas = [
        _parquet_table(rows[offset : offset + _PARQUET_BATCH_SIZE]).schema
        for offset in range(0, len(rows), _PARQUET_BATCH_SIZE)
    ]
    schema = pa.unify_schemas(schemas, promote_options="permissive")
    with pq.ParquetWriter(destination, schema, compression="zstd") as writer:
        for offset in range(0, len(rows), _PARQUET_BATCH_SIZE):
            writer.write_table(
                _parquet_table(
                    rows[offset : offset + _PARQUET_BATCH_SIZE],
                    schema=schema,
                )
            )


def _parquet_table(
    rows: list[dict],
    *,
    schema: pa.Schema | None = None,
) -> pa.Table:
    parquet_rows = [
        {key: _parquet_value(value) for key, value in row.items()}
        for row in rows
    ]
    return pa.Table.from_pylist(parquet_rows, schema=schema)


def _atomic_text(path: Path, content: str) -> None:
    _secure_text(Path(path), content)


def atomic_text(path: Path, content: str) -> None:
    """Write text atomically with restrictive file permissions."""
    _secure_text(Path(path), content)


def _safe_generation_id(value: object) -> str:
    text = str(value).strip()
    path = PurePosixPath(text)
    if (
        not text
        or path.is_absolute()
        or len(path.parts) != 1
        or path.name in {".", ".."}
        or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for character in text)
    ):
        raise ValueError("generation ID must be one safe path segment")
    return text


def _json_lines(rows: list[dict[str, Any]]) -> str:
    return "".join(
        json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n"
        for row in rows
    )


def _pointer_matches(
    snapshot: GenerationPointerSnapshot,
    conditions: GenerationPointerConditions,
) -> bool:
    pointer = snapshot.pointer
    if pointer is None:
        return conditions == GenerationPointerConditions.initial()
    return (
        snapshot.etag == conditions.etag
        and pointer.owner_id == conditions.owner_id
        and pointer.fence == conditions.fence
        and pointer.source_generation == conditions.source_generation
        and pointer.active_generation == conditions.active_generation
    )


def _validate_dataset_names(datasets: dict[str, list[dict]]) -> None:
    for name in datasets:
        if not isinstance(name, str):
            raise TypeError("Dataset name must be a string")
        text = str(name).strip()
        path = PurePosixPath(text)
        if (
            not text
            or text != name
            or path.is_absolute()
            or not path.parts
            or any(part in {".", ".."} for part in path.parts)
            or path.as_posix() != text
            or "\\" in text
        ):
            raise ValueError(f"Dataset name must be relative and contained: {name}")


def _declared_artifact_integrity(
    details: Mapping[str, Any],
    *,
    artifact_name: str,
) -> tuple[int, str, str]:
    row_count = details.get("rowCount")
    content_hash = details.get("contentHash")
    if (
        isinstance(row_count, bool)
        or not isinstance(row_count, int)
        or row_count < 0
    ):
        raise TypeError(
            f"Dataset generation row count is invalid: {artifact_name}"
        )
    content_hash = _required_sha256(
        content_hash,
        field=f"Dataset generation content hash: {artifact_name}",
    )
    integrity_hash = _required_sha256(
        details.get("integrityHash"),
        field=f"Dataset generation integrity hash: {artifact_name}",
    )
    return row_count, content_hash, integrity_hash


def _required_sha256(value: Any, *, field: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise TypeError(f"{field} is invalid")
    return value


def _required_nonempty_strings(
    manifest: Mapping[str, Any],
    field: str,
) -> list[str]:
    values = manifest.get(field)
    if (
        not isinstance(values, list)
        or not values
        or not all(isinstance(value, str) and bool(value.strip()) for value in values)
    ):
        raise TypeError(f"Dataset generation {field} are invalid")
    return values


def _required_unique_nonempty_strings(
    manifest: Mapping[str, Any],
    field: str,
) -> list[str]:
    values = _required_nonempty_strings(manifest, field)
    if len(values) != len(set(values)):
        raise ValueError(f"Dataset generation {field} contain duplicates")
    return values


def _validate_source_provenance(
    manifest: Mapping[str, Any], connection_ids: list[str], run_ids: list[str]
) -> None:
    if "sourceProvenance" not in manifest:
        return
    provenance = manifest["sourceProvenance"]
    if (
        not isinstance(provenance, dict)
        or set(provenance) != {"contract", "sources"}
        or provenance["contract"] != SOURCE_PROVENANCE_CONTRACT
    ):
        raise ValueError("Dataset generation source provenance contract is invalid")
    sources = provenance["sources"]
    if not isinstance(sources, list) or len(sources) != len(connection_ids):
        raise ValueError("Dataset generation source provenance cardinality is invalid")
    observed_connections: list[str] = []
    observed_runs: list[str] = []
    for source in sources:
        if not isinstance(source, dict) or set(source) != {
            "connectionId", "runId", "manifestIntegrityHash", "startedAt",
            "completedAt", "subscriptions", "queryVersion", "representation",
        }:
            raise ValueError("Dataset generation source provenance fields are invalid")
        connection, run = source["connectionId"], source["runId"]
        if (
            not isinstance(connection, str) or not connection.strip()
            or not isinstance(run, str) or not run.strip()
            or source["representation"] != "normalized_snapshot"
        ):
            raise ValueError("Dataset generation source provenance identity is invalid")
        _required_sha256(source["manifestIntegrityHash"], field="Source manifest integrity hash")
        subscriptions = source["subscriptions"]
        if subscriptions is not None and (
            not isinstance(subscriptions, list)
            or any(not isinstance(value, str) or not value.strip() for value in subscriptions)
            or len(set(subscriptions)) != len(subscriptions)
        ):
            raise ValueError("Source provenance subscription scope is invalid")
        version = source["queryVersion"]
        if version is not None and (not isinstance(version, str) or not version.strip()):
            raise ValueError("Source provenance query version is invalid")
        timestamps = []
        for field in ("startedAt", "completedAt"):
            value = source[field]
            if value is None:
                timestamps.append(None)
                continue
            try:
                stamp = datetime.fromisoformat(value)
            except (ValueError, TypeError) as exc:
                raise ValueError("Source provenance timestamps are invalid") from exc
            if stamp.tzinfo is None:
                raise ValueError("Source provenance timestamps require timezone")
            timestamps.append(stamp)
        started, completed = timestamps
        if started is not None and completed is not None and completed < started:
            raise ValueError("Source provenance timestamp ordering is invalid")
        observed_connections.append(connection)
        observed_runs.append(run)
    if (
        sorted(observed_connections) != sorted(connection_ids)
        or sorted(observed_runs) != sorted(run_ids)
        or len(set(observed_connections)) != len(observed_connections)
    ):
        raise ValueError("Dataset generation source provenance identities mismatch")


def _validate_source_partitions(datasets: dict[str, list[dict]]) -> None:
    """Validate staged Exposure partitions before any generation write."""

    partition_rows = datasets.get("exposure/source_partition_rows", [])
    status_rows = [
        row
        for row in datasets.get("situations/source_status", [])
        if row.get("partition_key")
    ]
    if not partition_rows and not status_rows:
        return

    required_status = {
        "partition_key",
        "connection_id",
        "source_family",
        "attempted_generation",
        "effective_generation",
        "attempted_at",
        "last_success_at",
        "row_count",
        "represented_count",
        "expected_count",
        "completeness",
        "safe_error_code",
        "safe_error_summary",
    }
    statuses: dict[str, dict[str, Any]] = {}
    for row in status_rows:
        missing = sorted(
            field
            for field in required_status
            if field not in row or row[field] is None
        )
        if missing:
            raise ValueError(
                "Invalid source partition status contract: " + ",".join(missing)
            )
        partition_key = str(row["partition_key"])
        if partition_key in statuses:
            raise ValueError("Duplicate source partition status")
        if row["completeness"] not in {
            "complete",
            "healthy-empty",
            "stale",
            "unavailable",
        }:
            raise ValueError("Invalid source partition completeness")
        expected = int(row["expected_count"])
        represented = int(row["represented_count"])
        row_count = int(row["row_count"])
        if expected < 1 or represented not in {0, 1} or row_count < 0:
            raise ValueError("Invalid source partition count")
        if row["completeness"] == "unavailable":
            if represented or row["effective_generation"]:
                raise ValueError("Invalid unavailable source partition")
        elif not represented or not row["effective_generation"]:
            raise ValueError("Invalid usable source partition")
        statuses[partition_key] = row

    actual_counts = {key: 0 for key in statuses}
    seen_rows: set[tuple[str, str, str]] = set()
    for row in partition_rows:
        required_row = {
            "partition_key",
            "query_name",
            "row_key",
            "payload_json",
            "effective_generation",
        }
        if any(field not in row or row[field] is None for field in required_row):
            raise ValueError("Invalid source partition row contract")
        partition_key = str(row["partition_key"])
        status = statuses.get(partition_key)
        if status is None:
            raise ValueError("Invalid source partition reference")
        identity = (
            partition_key,
            str(row["query_name"]),
            str(row["row_key"]),
        )
        if identity in seen_rows:
            raise ValueError("Duplicate source partition row")
        seen_rows.add(identity)
        if row["effective_generation"] != status["effective_generation"]:
            raise ValueError("Invalid source partition generation reference")
        try:
            payload = json.loads(str(row["payload_json"]))
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid source partition payload") from exc
        if not isinstance(payload, dict):
            raise TypeError("Invalid source partition payload")
        actual_counts[partition_key] += 1

    for partition_key, status in statuses.items():
        if actual_counts[partition_key] != int(status["row_count"]):
            raise ValueError("Invalid source partition row count")
        if status["completeness"] == "healthy-empty" and actual_counts[partition_key]:
            raise ValueError("Invalid healthy-empty source partition")


def _sorted_rows(rows: list[dict]) -> list[dict]:
    return sorted(
        (dict(row) for row in rows),
        key=lambda row: (
            json.dumps(_semantic(row), sort_keys=True, separators=(",", ":")),
            json.dumps(
                row,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ),
        ),
    )


def _semantic_hash(rows: list[dict]) -> str:
    digest = hashlib.sha256()
    encoder = json.JSONEncoder(
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    digest.update(b"[")
    for index, row in enumerate(rows):
        if index:
            digest.update(b",")
        for chunk in encoder.iterencode(_semantic(row)):
            digest.update(chunk.encode())
    digest.update(b"]")
    return digest.hexdigest()


def _canonical_hash(value: Any) -> str:
    """Hash canonical JSON incrementally without materializing one large string."""
    digest = hashlib.sha256()
    encoder = json.JSONEncoder(
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    for chunk in encoder.iterencode(value):
        digest.update(chunk.encode())
    return digest.hexdigest()


def _manifest_integrity_hash(manifest: Mapping[str, Any]) -> str:
    """Authenticate artifact declarations and all immutable run metadata."""
    datasets = manifest.get("datasets")
    if not isinstance(datasets, Mapping):
        raise TypeError("Dataset generation manifest datasets are invalid")
    metadata = {
        key: value
        for key, value in manifest.items()
        if key not in _MANIFEST_DERIVED_FIELDS
    }
    artifacts = {
        key: dict(value) if isinstance(value, Mapping) else value
        for key, value in datasets.items()
    }
    return _canonical_hash(
        {
            "artifacts": artifacts,
            "metadata": metadata,
        }
    )


def _semantic(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _semantic(item)
            for key, item in sorted(value.items())
            if key not in _VOLATILE_KEYS
        }
    if isinstance(value, list):
        return [_semantic(item) for item in value]
    return value


def _parquet_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    return value
