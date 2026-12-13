"""Everything a SQL-served inventory response needs that is not itself a SQL row set.

A product generation is immutable and its identity is published, not computed: the
source generation's manifest names its run id, observation time and query version, the
product manifest carries every table's row count, and the verified status sidecars carry
source states. This module reads only that published evidence, so serving never needs a
loaded in-memory ``InventoryService`` (which stays only as the publisher gate's reference).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from fabric.product_manifest import DomainProductManifest
from storage.product_reads import BoundedProductDocuments

from .group_projection import family_availability_map, group_lifecycle
from .models import (
    InventoryEvidence,
    InventorySourceStatus,
    MachineObservation,
    _text,
    group_key,
)
from .query_adapter import InventoryQueryUnavailableError
from .software_groups import SoftwareReadMetadata
from .status_store import InventoryStatusStore

_DEFAULT_QUERY_VERSION = "inventory-os-v1"
_OS_SOURCE_TYPES = ("azure_vm", "arc")


def _row_count(manifest: DomainProductManifest, logical_name: str) -> int:
    entry = next((item for item in manifest.tables if item.logical_name == logical_name), None)
    if entry is None or type(entry.row_count) is not int or entry.row_count < 0:
        raise InventoryQueryUnavailableError("Inventory product table row count is unavailable")
    return entry.row_count


@dataclass(frozen=True)
class ServedGeneration:
    """Published identity, source states and global counts of one verified generation."""

    metadata: SoftwareReadMetadata
    product_generation_id: str
    os_statuses: tuple[InventorySourceStatus, ...]
    software_state: str
    os_row_count: int
    software_row_count: int
    resource_row_count: int

    @property
    def generation_id(self) -> str:
        return self.metadata.generation_id

    @property
    def observed_at(self) -> str:
        return self.metadata.observed_at

    @property
    def query_version(self) -> str:
        return self.metadata.query_version

    def family_availability(self) -> dict[str, dict[str, Any]]:
        """Generation-global state and row count per family, as the loaded source reports."""
        return family_availability_map(
            os_state="ready", os_rows=self.os_row_count, software_state=self.software_state,
            software_rows=self.software_row_count, paas_rows=self.resource_row_count,
        )

    def os_source_status(self, counts: Mapping[str, int]) -> dict[str, dict[str, Any]]:
        """OS source states with row counts limited to the effective scope."""
        return {
            item.source_type: {**item.to_dict(), "row_count": int(counts.get(item.source_type, 0))}
            for item in sorted(self.os_statuses, key=lambda value: value.source_type)
        }


def read_served_generation(
    manifest: DomainProductManifest, *, product_root: Path | str, source_root: Path | str,
) -> ServedGeneration:
    """Read a generation's published identity without loading any of its rows."""
    snapshot = BoundedProductDocuments(source_root).read_snapshot(
        f"generations/{manifest.source_generation}/manifest.json"
    )
    payload = snapshot.payload if snapshot.exists else {}
    if payload.get("runId") != manifest.source_generation:
        raise InventoryQueryUnavailableError("Inventory source generation mismatch")
    observed_at = str(payload.get("startedAt") or "")
    if not observed_at:
        raise InventoryQueryUnavailableError("Inventory source timestamp is missing")
    query_version = str(payload.get("queryVersion") or _DEFAULT_QUERY_VERSION)
    statuses = InventoryStatusStore(product_root)
    by_type = {
        str(item.get("source_type") or ""): item
        for item in statuses.read(manifest, "inventory/source_status")
    }
    os_statuses: list[InventorySourceStatus] = []
    for source_type in _OS_SOURCE_TYPES:
        raw = by_type.get(source_type) or {}
        # A source without a published status row is "ready", as for the in-memory
        # source when none of its machines carry another state; a generation whose
        # machine rows say otherwise fails reconciliation instead of serving.
        state = str(raw.get("state") or "ready")
        os_statuses.append(InventorySourceStatus(
            source_type=source_type, state=state,
            observed_at=str(raw.get("observed_at") or observed_at),
            query_version=str(raw.get("query_version") or query_version),
            row_count=int(raw.get("row_count", 0)), error=str(raw.get("error") or ""),
            workspace_count=int(raw.get("workspace_count", 0)),
        ))
    logs = next(
        (
            item for item in statuses.read(manifest, "inventory/software_source_status")
            if str(item.get("source_type") or "") == "logs"
        ),
        {},
    )
    software_state = InventorySourceStatus(
        source_type="logs", state=str(logs.get("state") or "ready"),
    ).state
    return ServedGeneration(
        metadata=SoftwareReadMetadata(
            generation_id=manifest.source_generation, observed_at=observed_at,
            query_version=query_version,
        ),
        product_generation_id=manifest.product_generation_id,
        os_statuses=tuple(os_statuses), software_state=software_state,
        os_row_count=_row_count(manifest, "inventory/os_observations"),
        software_row_count=_row_count(manifest, "inventory/software_observations"),
        resource_row_count=_row_count(manifest, "inventory/resource_observations"),
    )


def os_identity_lifecycle(
    eol_review: Any, now: datetime, os_name: str, os_version: str
) -> dict[str, Any]:
    """Classify one OS name and version with the live operator catalog."""
    classification = eol_review.catalog().catalog.classify_product(os_name, os_version, now=now)
    return {
        "lifecycle_status": _text(classification.status.value, "Unknown"),
        "support_end": _text(classification.support_end) or None,
        "days_remaining": classification.days_remaining,
        "unknown": classification.status.value == "Unknown",
        "support_channel": _text(classification.support_channel),
        "lifecycle_evidence": list(classification.evidence),
    }


def classify_machine(row: MachineObservation, eol_review: Any, now: datetime) -> MachineObservation:
    """Classify one machine row exactly as the in-memory reference does."""
    classification = eol_review.catalog().catalog.classify_product(
        row.os_name, row.os_version, now=now
    )
    unknown = classification.status.value == "Unknown"
    return MachineObservation(**{
        **row.__dict__,
        "lifecycle_status": classification.status.value,
        "support_end": classification.support_end,
        "days_remaining": classification.days_remaining,
        "review_required": unknown or row.review_required,
        "support_channel": classification.support_channel,
        "lifecycle_evidence": classification.evidence,
    })


def os_group_entries(
    os_page: Any, lifecycle: Callable[[str, str], dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """OS group dictionaries and per-source machine counts from SQL name/version counts.

    The dictionaries are exactly ``OSGroup.to_dict()`` of the in-memory reference,
    in first-met order; callers sort for their own contract.
    """
    identities: dict[str, dict[str, Any]] = {}
    source_counts: dict[str, int] = {}
    for row in os_page.groups:
        key = group_key(row["os_name"], row["os_version"])
        group = identities.setdefault(key, {
            "os_name": row["os_name"], "os_version": row["os_version"],
            "machine_count": 0, "source_types": set(), "flagged": False,
        })
        if (group["os_name"], group["os_version"]) != (row["os_name"], row["os_version"]):
            raise InventoryQueryUnavailableError("Inventory SQL OS group key is ambiguous")
        group["machine_count"] += row["machine_count"]
        group["source_types"].add(row["source_type"])
        group["flagged"] = group["flagged"] or row["review_required"]
        source_counts[row["source_type"]] = (
            source_counts.get(row["source_type"], 0) + row["machine_count"]
        )
    entries: list[dict[str, Any]] = []
    for key, group in identities.items():
        classified = lifecycle(group["os_name"], group["os_version"])
        entries.append({
            "key": key, "os_name": group["os_name"], "os_version": group["os_version"],
            "machine_count": group["machine_count"],
            "source_types": sorted(group["source_types"]),
            "lifecycle_status": classified["lifecycle_status"],
            "support_end": classified["support_end"],
            "days_remaining": classified["days_remaining"],
            "review_required": classified["unknown"] or group["flagged"],
            "support_channel": classified["support_channel"],
            "lifecycle_evidence": classified["lifecycle_evidence"],
        })
    return entries, source_counts


def lifecycle_counts(entries: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in entries:
        bucket = group_lifecycle(entry)
        counts[bucket] = counts.get(bucket, 0) + entry["machine_count"]
    return counts


def generation_evidence(
    *, source_engine: str, logical_table: str, generation: ServedGeneration
) -> dict[str, str]:
    """One generation-level citation: the engine and published table, generation and time."""
    return {
        "source_engine": source_engine,
        "source_table": logical_table,
        "timestamp": generation.observed_at,
        "confidence": "high",
        "generation_id": generation.generation_id,
    }


def machine_evidence(
    *, source_engine: str, logical_table: str, row: Mapping[str, Any], generation: ServedGeneration
) -> InventoryEvidence:
    """The citation carried on one served row: the published table and the row's own time."""
    return InventoryEvidence(
        source_engine=source_engine, source_table=logical_table,
        observed_at=str(row.get("observed_at") or ""),
        source_id=str(row.get("resource_id") or ""), query_version=generation.query_version,
    )
