"""Immutable source identity and verification for ontology publication."""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fabric.dataset_mapper import ENTITY_FILES
from onboarding.inventory_coverage import validate_inventory_coverage
from storage.bounded_reads import BoundedReadUnsupportedError
from storage.datasets import DatasetStore
from storage.fs import ONELAKE_HOST
from storage.root_identity import capability_roots_are_disjoint

SOURCE_BINDING_VERSION = "ontology-ingestion-binding/v1"
INVENTORY_GRAPH_DATASETS = frozenset(
    {
        *(f"entities/{name}" for name in ENTITY_FILES if name != "Situation"),
        "relationships/relationships",
        "changes/resource_changes",
        "situations/situations",
        "situations/evidence",
        "situations/links",
        "situations/audit_events",
        "situations/source_status",
        "exposure/source_partition_rows",
    }
)
INVENTORY_PROOF_DATASETS = frozenset(
    {
        "entities/CostActual",
        "situations/source_status",
        "exposure/source_partition_rows",
    }
)
_FIELDS = frozenset(
    {
        "version",
        "connection_id",
        "tenant_id",
        "subscription_id",
        "logical_source_generation",
        "ingestion_generation",
        "manifest_digest",
        "source_root_digest",
        "observed_at",
    }
)
_DIGEST = re.compile(r"[0-9a-f]{64}")
_GENERATION = re.compile(r"[A-Za-z0-9_-]+")


def manifest_digest(manifest: Mapping[str, Any]) -> str:
    """Return the coordinator's canonical manifest digest."""
    data = json.dumps(manifest, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(data.encode()).hexdigest()


def source_root_digest(root: str | Path) -> str:
    """Identify an exact configured source root without disclosing its path."""
    value = str(root).strip()
    if not value:
        raise ValueError("ingestion_source_root_missing")
    if "://" in value:
        parts = urlsplit(value)
        if (
            parts.scheme.casefold() not in {"abfs", "abfss"}
            or not parts.netloc
            or parts.password is not None
            or parts.netloc.count("@") > 1
            or parts.query
            or parts.fragment
            or any(part in {".", ".."} for part in parts.path.split("/"))
        ):
            raise ValueError("ingestion_source_root_invalid")
        identity = f"{parts.scheme.casefold()}://{parts.netloc.casefold()}{parts.path.rstrip('/')}"
    else:
        identity = str(Path(value).expanduser().resolve())
    return hashlib.sha256(f"ingestion-source-root/v1:{identity}".encode()).hexdigest()


def validate_source_home(
    source_home: str, *, capability_roots: Iterable[str], production: bool
) -> str:
    """Validate a source capability independently of the worker control roots."""
    value = str(source_home).strip()
    if not value:
        raise ValueError("AIOPS_CONNECTOR_OUTPUT_DIR is required")
    try:
        source_root_digest(value)
        if "://" in value:
            parts = urlsplit(value)
            path = [segment for segment in parts.path.split("/") if segment]
            if (
                not value.startswith("abfss://")
                or not parts.username
                or parts.password is not None
                or parts.hostname != ONELAKE_HOST
                or parts.port is not None
                or len(path) < 3
                or path[1] != "Files"
                or "//" in parts.path
                or "%" in parts.netloc
                or "%" in parts.path
            ):
                raise ValueError("source must be an explicit OneLake Files root")
        elif production:
            raise ValueError("source must be an explicit OneLake Files root")
        elif not Path(value).expanduser().is_absolute():
            raise ValueError("local source must be an absolute path")
        if not capability_roots_are_disjoint([*capability_roots, value]):
            raise ValueError("source overlaps a worker control root")
    except ValueError as exc:
        raise ValueError(f"AIOPS_CONNECTOR_OUTPUT_DIR is invalid: {exc}") from exc
    return value


def build_source_binding(
    *,
    connection_id: str,
    tenant_id: str,
    subscription_id: str,
    logical_source_generation: str,
    ingestion_generation: str,
    manifest_hash: str,
    root_hash: str,
    observed_at: str,
) -> dict[str, str]:
    """Create a versioned immutable binding for a verified ingestion snapshot."""
    return validate_source_binding(
        {
            "version": SOURCE_BINDING_VERSION,
            "connection_id": connection_id,
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
            "logical_source_generation": logical_source_generation,
            "ingestion_generation": ingestion_generation,
            "manifest_digest": manifest_hash,
            "source_root_digest": root_hash,
            "observed_at": observed_at,
        },
        connection_id=connection_id,
        logical_source_generation=logical_source_generation,
    )


def validate_source_binding(
    value: object,
    *,
    connection_id: str,
    logical_source_generation: str,
) -> dict[str, str]:
    """Reject missing, malformed, or cross-dispatch source bindings."""
    if not isinstance(value, Mapping) or set(value) != _FIELDS:
        raise ValueError("ingestion_source_binding_missing_or_invalid")
    if any(not isinstance(item, str) or not item or item != item.strip() for item in value.values()):
        raise ValueError("ingestion_source_binding_invalid")
    binding = dict(value)
    if (
        binding["version"] != SOURCE_BINDING_VERSION
        or binding["connection_id"].casefold() != connection_id.strip().casefold()
        or binding["logical_source_generation"] != logical_source_generation
        or not _GENERATION.fullmatch(binding["ingestion_generation"])
        or not _DIGEST.fullmatch(binding["manifest_digest"])
        or not _DIGEST.fullmatch(binding["source_root_digest"])
    ):
        raise ValueError("ingestion_source_binding_conflict")
    try:
        observed_at = datetime.fromisoformat(binding["observed_at"])
    except ValueError as exc:
        raise ValueError("ingestion_source_observed_at_invalid") from exc
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("ingestion_source_observed_at_invalid")
    return binding


def _read_verified_bound_source(
    value: object,
    *,
    connection_id: str,
    logical_source_generation: str,
    source_root: str | Path,
    now: datetime,
    max_generation_bytes: int | None = None,
    require_bounded_reader: bool = False,
) -> tuple[dict[str, str], Mapping[str, Any]]:
    binding = validate_source_binding(
        value,
        connection_id=connection_id,
        logical_source_generation=logical_source_generation,
    )
    if source_root_digest(source_root) != binding["source_root_digest"]:
        raise ValueError("ingestion_source_root_conflict")
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("ingestion_source_verification_time_invalid")
    if "://" not in str(source_root) and not (
        Path(source_root).expanduser() / "generations"
    ).is_dir():
        raise FileNotFoundError("ingestion_source_root_missing")
    store = DatasetStore(source_root)
    reader = (
        getattr(store, "read_verified_generation", None)
        if require_bounded_reader
        else store.read_verified_generation
    )
    if require_bounded_reader:
        try:
            limit_parameter = (
                inspect.signature(reader).parameters.get("max_total_bytes")
                if callable(reader)
                else None
            )
        except (TypeError, ValueError):
            limit_parameter = None
        if limit_parameter is None or limit_parameter.kind not in {
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        }:
            raise BoundedReadUnsupportedError("ingestion_source_bounded_reader_unsupported")
    manifest, datasets = reader(
        binding["ingestion_generation"],
        required_datasets=INVENTORY_GRAPH_DATASETS,
        optional_datasets={"entities/Situation"},
        max_total_bytes=max_generation_bytes,
    )
    if manifest_digest(manifest) != binding["manifest_digest"]:
        raise ValueError("ingestion_source_manifest_conflict")
    validate_inventory_coverage(
        manifest=manifest,
        source_datasets=datasets,
        connection_id=binding["connection_id"],
        tenant_id=binding["tenant_id"],
        subscription_id=binding["subscription_id"],
        observed_at=datetime.fromisoformat(binding["observed_at"]).astimezone(UTC),
        now=now.astimezone(UTC),
    )
    return binding, manifest


def verify_bound_source(
    value: object,
    *,
    connection_id: str,
    logical_source_generation: str,
    source_root: str | Path,
    now: datetime,
) -> dict[str, str]:
    """Re-read a bound generation and require fresh, scoped, intact coverage."""
    binding, _manifest = _read_verified_bound_source(
        value,
        connection_id=connection_id,
        logical_source_generation=logical_source_generation,
        source_root=source_root,
        now=now,
    )
    return binding


@dataclass(frozen=True, repr=False)
class FreshBoundSource:
    """A verified ingestion binding with the limits of its observation times."""

    oldest_observed_at: datetime
    latest_observed_at: datetime
    _binding_json: bytes = field(repr=False)

    def binding(self) -> dict[str, str]:
        """Return a fresh copy of the exact verified source binding."""
        return json.loads(self._binding_json)


def verify_fresh_bound_source(
    value: object,
    *,
    connection_id: str,
    logical_source_generation: str,
    source_root: str | Path,
    now: datetime,
    max_age_seconds: float,
    max_generation_bytes: int | None = None,
) -> FreshBoundSource:
    """Verify source coverage and require every observation within a strict SLO.

    Unlike general publication coverage, this rejects any future observation.
    It verifies source provenance, not individual resource lifecycle or what a
    Data Agent queried.
    """
    fresh, _manifest = _verify_fresh_bound_source_with_manifest(
        value,
        connection_id=connection_id,
        logical_source_generation=logical_source_generation,
        source_root=source_root,
        now=now,
        max_age_seconds=max_age_seconds,
        max_generation_bytes=max_generation_bytes,
    )
    return fresh


def _verify_fresh_bound_source_with_manifest(
    value: object,
    *,
    connection_id: str,
    logical_source_generation: str,
    source_root: str | Path,
    now: datetime,
    max_age_seconds: float,
    max_generation_bytes: int | None,
    require_bounded_reader: bool = False,
) -> tuple[FreshBoundSource, Mapping[str, Any]]:
    try:
        valid_limit = (
            not isinstance(max_age_seconds, bool)
            and isinstance(max_age_seconds, (int, float))
            and math.isfinite(max_age_seconds)
            and max_age_seconds > 0
        )
    except OverflowError:
        valid_limit = False
    if not valid_limit:
        raise ValueError("ingestion_source_freshness_limit_invalid")
    binding, manifest = _read_verified_bound_source(
        value,
        connection_id=connection_id,
        logical_source_generation=logical_source_generation,
        source_root=source_root,
        now=now,
        max_generation_bytes=max_generation_bytes,
        require_bounded_reader=require_bounded_reader,
    )
    observations = [
        datetime.fromisoformat(binding["observed_at"]).astimezone(UTC),
        *(
            datetime.fromisoformat(query["completed_at"]).astimezone(UTC)
            for query in manifest["ontologyInventory"]["queries"]
        ),
    ]
    current = now.astimezone(UTC)
    oldest, latest = min(observations), max(observations)
    if latest > current or (current - oldest).total_seconds() > max_age_seconds:
        raise ValueError("ingestion_source_stale_or_future")
    return (
        FreshBoundSource(
            oldest_observed_at=oldest,
            latest_observed_at=latest,
            _binding_json=json.dumps(binding, sort_keys=True, separators=(",", ":")).encode(),
        ),
        manifest,
    )
