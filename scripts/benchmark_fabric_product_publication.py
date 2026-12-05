"""Benchmark report helpers; deployed baseline capture is not yet available."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from storage.datasets import DatasetStore

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

WARMUP_COUNT = 5
MEASUREMENT_COUNT = 20
_SHA256_RE = re.compile(r"sha256:[0-9a-f]{64}")
_COMMIT_RE = re.compile(r"[0-9a-f]{40,64}")
_ACR_REGISTRY_RE = re.compile(r"[a-z0-9]{5,50}")
_ACR_RUN_ID_RE = re.compile(r"[A-Za-z0-9]{1,64}")
_BUILD_RUN_TYPE_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{0,31}")
_SOURCE_GENERATION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_RAW_IDENTIFIER_RE = re.compile(
    r"(?i)(/subscriptions/|/tenants/|/workspaces/|"
    r"https?://|accountkey=|client_secret|password=|"
    r"tenant[_ -]?id|subscription[_ -]?id|workspace[_ -]?id|"
    r"capacity[_ -]?id|endpoint)"
)


def _validate_fingerprint(name: str, value: str) -> None:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(f"{name} must be a sanitized sha256 fingerprint")


def _percentile(samples: Sequence[float], percentile: float) -> float:
    ordered = sorted(samples)
    return round(ordered[math.ceil(percentile * len(ordered)) - 1], 3)


@dataclass(frozen=True, slots=True)
class PublicationBenchmarkArm:
    """Timing and table-count evidence for one publication arm."""

    name: str
    table_count: int
    warmup_ms: tuple[float, ...]
    measurement_ms: tuple[float, ...]

    def __post_init__(self) -> None:
        if self.name != "legacy_full_sync":
            raise ValueError("only the legacy_full_sync benchmark arm is allowed")
        if (
            isinstance(self.table_count, bool)
            or not isinstance(self.table_count, int)
            or self.table_count <= 0
        ):
            raise ValueError("measured table_count must be a positive integer")
        if len(self.warmup_ms) != WARMUP_COUNT:
            raise ValueError(f"exactly {WARMUP_COUNT} warmups are required")
        if len(self.measurement_ms) != MEASUREMENT_COUNT:
            raise ValueError(f"exactly {MEASUREMENT_COUNT} measurements are required")
        if any(
            not math.isfinite(sample) or sample < 0
            for sample in (*self.warmup_ms, *self.measurement_ms)
        ):
            raise ValueError("benchmark durations must be finite and non-negative")

    @property
    def p50_ms(self) -> float:
        return _percentile(self.measurement_ms, 0.50)

    @property
    def p95_ms(self) -> float:
        return _percentile(self.measurement_ms, 0.95)


@dataclass(frozen=True, slots=True)
class PublicationBuildProvenance:
    """Immutable registry build record tied to the measured image digest."""

    registry: str
    run_id: str
    run_type: str
    image_digest: str
    source_revision: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.registry, str) or not _ACR_REGISTRY_RE.fullmatch(
            self.registry
        ):
            raise ValueError("build registry must be a valid ACR registry name")
        if not isinstance(self.run_id, str) or not _ACR_RUN_ID_RE.fullmatch(
            self.run_id
        ):
            raise ValueError("build run_id must be an immutable run identifier")
        if not isinstance(self.run_type, str) or not _BUILD_RUN_TYPE_RE.fullmatch(
            self.run_type
        ):
            raise ValueError("build run_type must be a safe identifier")
        if not isinstance(self.image_digest, str) or not _SHA256_RE.fullmatch(
            self.image_digest
        ):
            raise ValueError("build image_digest must be an immutable sha256 digest")
        if self.source_revision is not None and (
            not isinstance(self.source_revision, str)
            or not _COMMIT_RE.fullmatch(self.source_revision)
        ):
            raise ValueError("build source_revision must be a full Git commit hash")


@dataclass(frozen=True, slots=True)
class PublicationBenchmarkReport:
    """Sanitized samples and caller-supplied identity, not runtime attestation."""

    arm: PublicationBenchmarkArm
    source_generation: str
    source_manifest_hash: str
    inventory_generation: str
    inventory_manifest_hash: str
    captured_at: str
    deployed_evidence: bool
    deployment_fingerprint: str
    capacity_fingerprint: str
    config_digest: str
    image_digest: str
    implementation_commit: str | None = None
    build_provenance: PublicationBuildProvenance | None = None

    def __post_init__(self) -> None:
        for field_name in ("source_generation", "inventory_generation"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not _SOURCE_GENERATION_RE.fullmatch(value):
                raise ValueError(f"{field_name} must be a safe immutable generation ID")
        _validate_fingerprint("source_manifest_hash", self.source_manifest_hash)
        _validate_fingerprint("inventory_manifest_hash", self.inventory_manifest_hash)
        for field_name in (
            "deployment_fingerprint",
            "capacity_fingerprint",
            "config_digest",
        ):
            _validate_fingerprint(field_name, getattr(self, field_name))
        if not isinstance(self.deployed_evidence, bool):
            raise TypeError("deployed_evidence must be a boolean")
        if not isinstance(self.image_digest, str) or not _SHA256_RE.fullmatch(
            self.image_digest
        ):
            raise ValueError("image_digest must be an immutable sha256 digest")
        if (self.implementation_commit is None) == (self.build_provenance is None):
            raise ValueError(
                "provide exactly one of implementation_commit or build_provenance"
            )
        if self.implementation_commit is not None and (
            not isinstance(self.implementation_commit, str)
            or not _COMMIT_RE.fullmatch(self.implementation_commit)
        ):
            raise ValueError("implementation_commit must be a full Git commit hash")
        if self.build_provenance is not None:
            if not isinstance(self.build_provenance, PublicationBuildProvenance):
                raise TypeError("build_provenance must be a PublicationBuildProvenance")
            if self.build_provenance.image_digest != self.image_digest:
                raise ValueError("build provenance image digest does not match report")
        if not isinstance(self.captured_at, str):
            raise TypeError("captured_at must be an ISO-8601 timestamp")
        try:
            captured = datetime.fromisoformat(self.captured_at)
        except ValueError as exc:
            raise ValueError("captured_at must be an ISO-8601 timestamp") from exc
        if captured.tzinfo is None:
            raise ValueError("captured_at must include a timezone")
        values = asdict(self)
        if any(
            isinstance(value, str) and _RAW_IDENTIFIER_RE.search(value)
            for value in _walk_values(values)
        ):
            raise ValueError("report contains a raw operational identifier")


def _walk_values(value: object) -> Sequence[object]:
    if isinstance(value, Mapping):
        return tuple(
            item
            for pair in value.items()
            for item in (*_walk_values(pair[0]), *_walk_values(pair[1]))
        )
    if isinstance(value, (list, tuple)):
        return tuple(item for child in value for item in _walk_values(child))
    return (value,)


def verify_frozen_legacy_source(
    store: DatasetStore,
    *,
    source_generation: str,
    source_manifest_hash: str,
    expected_connection_ids: Sequence[str],
    assert_lock_held: Callable[[], None],
) -> None:
    """Verify both source families and their scope under the source lease.

    This is only a source preflight, not proof of deployed execution or
    discovery completeness.
    """
    from intelligence.inventory.combine import _load_combined_inventory_generation
    from storage.datasets import source_run_binding

    _validate_fingerprint("source_manifest_hash", source_manifest_hash)
    if (
        not expected_connection_ids
        or any(
            not isinstance(value, str) or not value.strip() or value != value.strip()
            for value in expected_connection_ids
        )
        or len(set(expected_connection_ids)) != len(expected_connection_ids)
    ):
        raise ValueError("expected connection scope must contain unique connection IDs")
    assert_lock_held()
    manifest = store.verify_combined_activation_generation(source_generation)
    run_id, integrity_hash = source_run_binding(manifest)
    if run_id != source_generation or integrity_hash != source_manifest_hash.removeprefix(
        "sha256:"
    ):
        raise ValueError("frozen source generation or manifest hash does not match")
    if set(manifest["sourceConnectionIds"]) != set(expected_connection_ids):
        raise ValueError("frozen source generation does not match the connection scope")
    assert_lock_held()
    _, inventory_manifest = _load_combined_inventory_generation(
        store,
        source_run_id=source_generation,
        expected_manifest_hash=integrity_hash,
    )
    if inventory_manifest != manifest:
        raise ValueError("inventory and discovery source manifests do not match")
    assert_lock_held()


def verify_paired_legacy_sources(
    store: DatasetStore,
    *,
    source_generation: str,
    source_manifest_hash: str,
    inventory_generation: str,
    inventory_manifest_hash: str,
    expected_connection_ids: Sequence[str],
    assert_lock_held: Callable[[], None],
) -> None:
    """Verify that both legacy publications consume the same inventory rows."""
    from intelligence.inventory.combine import _load_combined_inventory_generation

    _validate_fingerprint("inventory_manifest_hash", inventory_manifest_hash)
    verify_frozen_legacy_source(
        store,
        source_generation=source_generation,
        source_manifest_hash=source_manifest_hash,
        expected_connection_ids=expected_connection_ids,
        assert_lock_held=assert_lock_held,
    )
    assert_lock_held()
    broad_inventory, _ = _load_combined_inventory_generation(
        store,
        source_run_id=source_generation,
        expected_manifest_hash=source_manifest_hash.removeprefix("sha256:"),
    )
    narrow_inventory, narrow_manifest = _load_combined_inventory_generation(
        store,
        source_run_id=inventory_generation,
        expected_manifest_hash=inventory_manifest_hash.removeprefix("sha256:"),
    )
    if set(narrow_manifest.get("sourceConnectionIds", [])) != set(
        expected_connection_ids
    ):
        raise ValueError("narrow inventory generation does not match the connection scope")
    if narrow_inventory != broad_inventory:
        raise ValueError("inventory rows differ between the source generations")
    assert_lock_held()


@dataclass(frozen=True, slots=True)
class LegacyDiscoverySource:
    """Trusted connection scope and store for an independent source preflight."""

    store: DatasetStore
    tenant_id: str
    subscription_id: str


def verify_legacy_discovery_coverage(
    store: DatasetStore,
    *,
    source_generation: str,
    source_manifest_hash: str,
    sources: Mapping[str, LegacyDiscoverySource],
    observed_at: datetime,
    now: datetime,
    assert_lock_held: Callable[[], None],
) -> None:
    """Check pinned per-connection acquisition proof; this is not capture evidence.

    The caller must independently obtain connection roots and scopes from the
    selected setup. This does not prove that the combined graph was correctly
    merged or that any remote write is fenced.
    """
    from onboarding.inventory_coverage import validate_inventory_coverage
    from ontology_discovery.source_binding import INVENTORY_GRAPH_DATASETS

    from storage.datasets import source_run_binding

    _validate_fingerprint("source_manifest_hash", source_manifest_hash)
    if not sources or any(
        not isinstance(key, str) or not key or key != key.strip() for key in sources
    ):
        raise ValueError("discovery sources must name the expected connections")
    assert_lock_held()
    combined = store.verify_combined_activation_generation(source_generation)
    run_id, integrity_hash = source_run_binding(combined)
    if run_id != source_generation or integrity_hash != source_manifest_hash.removeprefix(
        "sha256:"
    ):
        raise ValueError("frozen source generation or manifest hash does not match")
    if set(combined["sourceConnectionIds"]) != set(sources):
        raise ValueError("discovery sources do not match the combined connection scope")
    provenance = combined.get("sourceProvenance")
    if (
        not isinstance(provenance, Mapping)
        or set(provenance) != {"contract", "sources"}
        or provenance["contract"] != "combined-source-provenance/v1"
        or not isinstance(provenance["sources"], list)
    ):
        raise ValueError("combined discovery source provenance is missing or invalid")
    entries = provenance["sources"]
    fields = {
        "connectionId", "runId", "manifestIntegrityHash", "startedAt", "completedAt",
        "subscriptions", "queryVersion", "representation",
    }
    if any(not isinstance(entry, Mapping) or set(entry) != fields for entry in entries):
        raise ValueError("combined discovery source provenance is invalid")
    by_connection = {entry["connectionId"]: entry for entry in entries}
    if (
        len(by_connection) != len(entries)
        or set(by_connection) != set(sources)
        or any(not isinstance(entry["runId"], str) or not entry["runId"] for entry in entries)
        or sorted(entry["runId"] for entry in entries) != sorted(combined["sourceRunIds"])
    ):
        raise ValueError("combined discovery source bindings are inconsistent")
    for connection_id, source in sources.items():
        entry = by_connection[connection_id]
        if not isinstance(source, LegacyDiscoverySource):
            raise TypeError("discovery source must be a LegacyDiscoverySource")
        if entry["representation"] != "normalized_snapshot":
            raise ValueError("combined discovery source representation is invalid")
        _validate_fingerprint("source manifest hash", f"sha256:{entry['manifestIntegrityHash']}")
        assert_lock_held()
        manifest, datasets = source.store.read_verified_generation(
            entry["runId"],
            required_datasets=INVENTORY_GRAPH_DATASETS,
            optional_datasets={"entities/Situation"},
        )
        if manifest.get("integrityHash") != entry["manifestIntegrityHash"] or any(
            manifest.get(field) != entry[field]
            for field in ("startedAt", "completedAt", "subscriptions", "queryVersion")
        ):
            raise ValueError("discovery source manifest does not match combined provenance")
        validate_inventory_coverage(
            manifest=manifest,
            source_datasets=datasets,
            connection_id=connection_id,
            tenant_id=source.tenant_id,
            subscription_id=source.subscription_id,
            observed_at=observed_at,
            now=now,
        )
        assert_lock_held()


def verify_legacy_discovery_replay(
    store: DatasetStore,
    *,
    source_generation: str,
    source_manifest_hash: str,
    replay_store: DatasetStore,
    replay_generation: str,
    replay_manifest_hash: str,
    assert_lock_held: Callable[[], None],
) -> None:
    """Compare verified dataset contents with an independently produced replay.

    The caller must attest that the replay used the exact deployed merger and
    verified pinned inputs. Matching manifests alone do not prove execution,
    source coverage, or the safety of any subsequent publication.
    """
    from storage.datasets import source_run_binding
    from storage.root_identity import capability_roots_are_disjoint

    _validate_fingerprint("source_manifest_hash", source_manifest_hash)
    _validate_fingerprint("replay_manifest_hash", replay_manifest_hash)
    if not capability_roots_are_disjoint(
        [str(store.document_root), str(replay_store.document_root)]
    ):
        raise ValueError("discovery replay store must be isolated from the source")
    assert_lock_held()
    original = store.verify_combined_activation_generation(source_generation)
    original_id, original_hash = source_run_binding(original)
    if original_id != source_generation or original_hash != source_manifest_hash.removeprefix(
        "sha256:"
    ):
        raise ValueError("source generation or manifest hash does not match")
    assert_lock_held()
    replay = replay_store.verify_combined_activation_generation(replay_generation)
    replay_id, replay_hash = source_run_binding(replay)
    if replay_id != replay_generation or replay_hash != replay_manifest_hash.removeprefix(
        "sha256:"
    ):
        raise ValueError("replay generation or manifest hash does not match")
    provenance = original.get("sourceProvenance")
    if (
        not isinstance(provenance, Mapping)
        or provenance.get("contract") != "combined-source-provenance/v1"
        or not isinstance(provenance.get("sources"), list)
        or not provenance["sources"]
        or provenance != replay.get("sourceProvenance")
        or original["sourceConnectionIds"] != replay["sourceConnectionIds"]
        or original["sourceRunIds"] != replay["sourceRunIds"]
    ):
        raise ValueError("replay source provenance differs from the original")
    original_datasets = {
        name: (details["rowCount"], details["integrityHash"])
        for name, details in original["datasets"].items()
    }
    replay_datasets = {
        name: (details["rowCount"], details["integrityHash"])
        for name, details in replay["datasets"].items()
    }
    if original_datasets != replay_datasets:
        raise ValueError("replay dataset contents differ from the original")
    assert_lock_held()


class _LegacySyncResult(Protocol):
    @property
    def source_run_id(self) -> str: ...
    @property
    def status(self) -> str: ...
    @property
    def failed_records(self) -> int: ...
    @property
    def tables(self) -> tuple[str, ...]: ...


class _LegacySyncProgress(Protocol):
    @property
    def completed_tables(self) -> int: ...
    @property
    def total_tables(self) -> int: ...
    @property
    def remaining_tables(self) -> int: ...
    @property
    def table_name(self) -> str: ...
    @property
    def resumed_tables(self) -> int: ...
    @property
    def skipped_tables(self) -> int: ...
    @property
    def checkpoint_state(self) -> str: ...
    @property
    def checkpoint_id(self) -> str: ...


def verify_fresh_legacy_sync(
    result: _LegacySyncResult,
    progress: Sequence[_LegacySyncProgress],
    *,
    source_generation: str,
) -> None:
    """Reject cached or resumed broad sync results as full-sync samples."""
    if (
        result.status != "completed"
        or result.failed_records != 0
        or result.source_run_id != source_generation
        or not result.tables
    ):
        raise ValueError("broad sync result does not match the successful source")
    if not progress:
        raise ValueError("broad sync has no fresh table publication events")
    tables = set(result.tables)
    checkpoint_id = progress[0].checkpoint_id
    if any(
        event.table_name not in tables
        or event.resumed_tables != 0
        or event.skipped_tables != 0
        or event.checkpoint_state != "persisted"
        or type(event.completed_tables) is not int
        or event.completed_tables != index
        or type(event.total_tables) is not int
        or event.total_tables != len(progress)
        or type(event.remaining_tables) is not int
        or event.remaining_tables != len(progress) - index
        or event.checkpoint_id != checkpoint_id
        for index, event in enumerate(progress, start=1)
    ) or (
        not isinstance(checkpoint_id, str)
        or not checkpoint_id.strip()
        or len({event.table_name for event in progress}) != len(progress)
        or len(tables) != len(result.tables)
    ):
        raise ValueError("broad sync used resumed or inconsistent table publication")
    # The deployed sync records this metadata table outside the progress callback.
    if tables - {event.table_name for event in progress} - {"metadata_source_status"}:
        raise ValueError("broad sync has incomplete table publication events")


@dataclass(frozen=True, slots=True)
class LegacyPublicationMeasurement:
    """Observed table count and broad-sync activity from one publication."""

    table_count: int
    inventory_generation: str
    inventory_result: Mapping[str, object]
    sync_result: _LegacySyncResult
    sync_progress: tuple[_LegacySyncProgress, ...]


def verify_legacy_inventory_publication(
    result: Mapping[str, object], *, inventory_generation: str
) -> frozenset[str]:
    """Verify the narrow publisher's completed result and actual table set."""
    from intelligence.inventory.fabric_contracts import INVENTORY_FABRIC_CONTRACTS

    if (
        not isinstance(result, Mapping)
        or result.get("status") != "completed"
        or result.get("runId") != inventory_generation
    ):
        raise ValueError("inventory publication did not complete for the pinned source")
    expected_tables = {
        name: contract.table_name
        for name, contract in INVENTORY_FABRIC_CONTRACTS.items()
    }
    tables = result.get("fabricTables")
    writes = result.get("fabricTableWrites")
    if (
        not isinstance(tables, Mapping)
        or tables != expected_tables
        or not isinstance(writes, Mapping)
        or set(writes) != set(expected_tables.values())
    ):
        raise ValueError("inventory publication table evidence is incomplete")
    for write in writes.values():
        if not isinstance(write, Mapping):
            raise TypeError("inventory publication write evidence must be a mapping")
        rows_processed = write.get("rowsProcessed")
        version = write.get("version")
        retained = write.get("retained", False)
        if (
            isinstance(rows_processed, bool)
            or not isinstance(rows_processed, int)
            or rows_processed < 0
            or not isinstance(write.get("skipped"), bool)
            or not isinstance(retained, bool)
            or "version" not in write
            or (
                version is not None
                and (isinstance(version, bool) or not isinstance(version, int) or version < 0)
            )
        ):
            raise ValueError("inventory publication write evidence is invalid")
        if retained:
            raise ValueError("inventory publication retained rows from a prior generation")
    return frozenset(expected_tables.values())


def run_legacy_publication_baseline(
    publish_generation: Callable[[str, str, str, str], LegacyPublicationMeasurement],
    *,
    source_generation: str,
    source_manifest_hash: str,
    inventory_generation: str,
    inventory_manifest_hash: str,
    assert_lock_held: Callable[[], None],
    deployment_fingerprint: str,
    capacity_fingerprint: str,
    config_digest: str,
    image_digest: str,
    implementation_commit: str | None = None,
    build_provenance: PublicationBuildProvenance | None = None,
    captured_at: str | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> PublicationBenchmarkReport:
    """Measure unattested samples; supplied identity does not prove deployment."""
    placeholder_arm = PublicationBenchmarkArm(
        name="legacy_full_sync",
        table_count=1,
        warmup_ms=(0.0,) * WARMUP_COUNT,
        measurement_ms=(0.0,) * MEASUREMENT_COUNT,
    )
    PublicationBenchmarkReport(
        arm=placeholder_arm,
        source_generation=source_generation,
        source_manifest_hash=source_manifest_hash,
        inventory_generation=inventory_generation,
        inventory_manifest_hash=inventory_manifest_hash,
        captured_at=captured_at or datetime.now().astimezone().isoformat(),
        deployed_evidence=False,
        deployment_fingerprint=deployment_fingerprint,
        capacity_fingerprint=capacity_fingerprint,
        config_digest=config_digest,
        image_digest=image_digest,
        implementation_commit=implementation_commit,
        build_provenance=build_provenance,
    )

    warmup_ms: list[float] = []
    measurement_ms: list[float] = []
    table_count: int | None = None
    sync_tables: frozenset[str] | None = None
    for index in range(WARMUP_COUNT + MEASUREMENT_COUNT):
        assert_lock_held()
        started = clock()
        observation = publish_generation(
            source_generation,
            source_manifest_hash,
            inventory_generation,
            inventory_manifest_hash,
        )
        elapsed_ms = (clock() - started) * 1000
        assert_lock_held()
        if not isinstance(observation, LegacyPublicationMeasurement):
            raise TypeError("publisher must return a LegacyPublicationMeasurement")
        if observation.inventory_generation != inventory_generation:
            raise ValueError("inventory generation does not match the pinned source")
        inventory_tables = verify_legacy_inventory_publication(
            observation.inventory_result, inventory_generation=inventory_generation
        )
        verify_fresh_legacy_sync(
            observation.sync_result,
            observation.sync_progress,
            source_generation=source_generation,
        )
        observed_table_count = observation.table_count
        if (
            isinstance(observed_table_count, bool)
            or not isinstance(observed_table_count, int)
            or observed_table_count <= 0
            or observed_table_count
            != len(inventory_tables | set(observation.sync_result.tables))
        ):
            raise ValueError("publisher must return a complete measured table count")
        if table_count is None:
            table_count = observed_table_count
        elif table_count != observed_table_count:
            raise ValueError("measured table count changed during the frozen generation")
        observed_sync_tables = frozenset(observation.sync_result.tables)
        if sync_tables is None:
            sync_tables = observed_sync_tables
        elif sync_tables != observed_sync_tables:
            raise ValueError("broad sync table set changed during the frozen generation")
        (warmup_ms if index < WARMUP_COUNT else measurement_ms).append(elapsed_ms)

    return PublicationBenchmarkReport(
        arm=PublicationBenchmarkArm(
            name="legacy_full_sync",
            table_count=table_count or 0,
            warmup_ms=tuple(warmup_ms),
            measurement_ms=tuple(measurement_ms),
        ),
        source_generation=source_generation,
        source_manifest_hash=source_manifest_hash,
        inventory_generation=inventory_generation,
        inventory_manifest_hash=inventory_manifest_hash,
        captured_at=captured_at or datetime.now().astimezone().isoformat(),
        deployed_evidence=False,
        deployment_fingerprint=deployment_fingerprint,
        capacity_fingerprint=capacity_fingerprint,
        config_digest=config_digest,
        image_digest=image_digest,
        implementation_commit=implementation_commit,
        build_provenance=build_provenance,
    )


def write_publication_benchmark_report(
    path: str | Path,
    report: PublicationBenchmarkReport,
    *,
    assert_lock_held: Callable[[], None],
) -> str:
    """Refuse sealing until deployed execution and source evidence are attested."""
    raise RuntimeError(
        "unattested publication samples cannot be sealed as a deployed baseline; "
        "the deployed capture path is not available"
    )


def _write_publication_benchmark_report(
    path: str | Path,
    report: PublicationBenchmarkReport,
    *,
    assert_lock_held: Callable[[], None],
) -> str:
    """Serialize a report once; this helper does not attest its contents."""
    assert_lock_held()
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        **asdict(report),
        "p50_ms": report.arm.p50_ms,
        "p95_ms": report.arm.p95_ms,
    }
    encoded = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    temporary_path: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
        )
        temporary_path = Path(temporary_name)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary_path, 0o444)
        assert_lock_held()
        os.link(temporary_path, destination)
        directory_fd = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return hashlib.sha256(encoded).hexdigest()


def _environment_argument(name: str) -> str:
    return os.environ.get(name, "")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Validate baseline inputs; deployed legacy capture is not yet available."
        )
    )
    parser.add_argument("--legacy-only", action="store_true")
    parser.add_argument("--require-deployed-baseline", action="store_true")
    parser.add_argument("--output", required=True)
    parser.add_argument(
        "--source-root",
        default=_environment_argument("AIOPS_INVENTORY_COMBINED_ROOT"),
    )
    parser.add_argument(
        "--fabric-config", default=_environment_argument("AIOPS_FABRIC_CONFIG")
    )
    parser.add_argument(
        "--source-run-id", default=_environment_argument("INVENTORY_SOURCE_RUN_ID")
    )
    parser.add_argument(
        "--source-manifest-hash",
        default=_environment_argument("INVENTORY_SOURCE_MANIFEST_HASH"),
    )
    parser.add_argument(
        "--inventory-generation",
        default=_environment_argument("INVENTORY_NARROW_GENERATION"),
    )
    parser.add_argument(
        "--inventory-manifest-hash",
        default=_environment_argument("INVENTORY_NARROW_MANIFEST_HASH"),
    )
    parser.add_argument(
        "--deployment-fingerprint",
        default=_environment_argument("INVENTORY_DEPLOYMENT_FINGERPRINT"),
    )
    parser.add_argument(
        "--capacity-fingerprint",
        default=_environment_argument("INVENTORY_CAPACITY_FINGERPRINT"),
    )
    parser.add_argument(
        "--config-digest", default=_environment_argument("INVENTORY_CONFIG_DIGEST")
    )
    parser.add_argument(
        "--image-digest", default=_environment_argument("INVENTORY_IMAGE_DIGEST")
    )
    parser.add_argument(
        "--implementation-commit",
        default=_environment_argument("INVENTORY_IMPLEMENTATION_COMMIT"),
    )
    parser.add_argument(
        "--build-registry", default=_environment_argument("INVENTORY_BUILD_REGISTRY")
    )
    parser.add_argument(
        "--build-run-id", default=_environment_argument("INVENTORY_BUILD_RUN_ID")
    )
    parser.add_argument(
        "--build-run-type", default=_environment_argument("INVENTORY_BUILD_RUN_TYPE")
    )
    parser.add_argument(
        "--build-source-revision",
        default=_environment_argument("INVENTORY_BUILD_SOURCE_REVISION"),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.legacy_only or not args.require_deployed_baseline:
        print(
            "error: only --legacy-only --require-deployed-baseline is supported",
            file=sys.stderr,
        )
        return 2
    required = (
        "source_root",
        "fabric_config",
        "source_run_id",
        "source_manifest_hash",
        "inventory_generation",
        "inventory_manifest_hash",
        "deployment_fingerprint",
        "capacity_fingerprint",
        "config_digest",
        "image_digest",
    )
    missing = [name for name in required if not str(getattr(args, name)).strip()]
    if missing:
        print(
            f"error: missing required baseline inputs: {', '.join(missing)}",
            file=sys.stderr,
        )
        return 2
    build_values = (
        args.build_registry,
        args.build_run_id,
        args.build_run_type,
        args.build_source_revision,
    )
    has_build_values = any(str(value).strip() for value in build_values)
    has_complete_build = all(
        str(value).strip()
        for value in build_values[:3]
    )
    if has_build_values and not has_complete_build:
        print(
            "error: build provenance requires registry, run ID, and run type",
            file=sys.stderr,
        )
        return 2
    if bool(args.implementation_commit) == has_complete_build:
        print(
            "error: provide exactly one of implementation commit or build provenance",
            file=sys.stderr,
        )
        return 2

    print(
        "error: deployed execution and image identity are not independently "
        "verified; this CLI cannot capture a deployed baseline yet",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
