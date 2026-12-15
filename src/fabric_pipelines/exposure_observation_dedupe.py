"""Write-time dedupe of unchanged Exposure observations (``FABRIC_EXPOSURE_OBSERVATION_DEDUPE``).

Why: for Defender families the provider time that feeds ``event_time`` (and the
payload's ``last_assessed_at``) moves on every run, so every run mints a new
``observation_id`` for every key although nothing about the finding changed
(~28k new rows per run). Identity is deliberately NOT changed (see
``docs/EXPOSURE_HISTORY_MODES.md``); instead an incoming observation is dropped
when its *stable content* equals the stable content of the latest persisted
observation of the same ``current_key``.

Modes
-----
``off`` (default)
    Byte-for-byte the previous behaviour; no index is built.
``shadow``
    Computes what ``on`` would drop, publishes everything exactly like ``off``
    and reports counts only.
``on``
    Drops the redundant observations before they are written. **Not enabled
    anywhere by default.** It changes the meaning of derived values; see the
    owner decisions D1-D4 below.

Owner decisions required before ``on`` (design: exposure-churn-fix-design.md)
-----------------------------------------------------------------------------
D1  ``observation_count`` becomes "recorded state changes", not "runs seen";
    Gold fact ``source_generation_id`` / ``source_observation_id`` and the
    findings' ``ingested_at`` / ``run_at`` / ``published_at`` mean "as of the
    last recorded change". Existing keys keep their historic (inflated) counts.
D2  ``last_observed_at`` and the Gold current ``timestamp`` freeze at the last
    recorded change (no ``silver_exposure_last_seen`` heartbeat table).
D3  Whether to compact the existing redundant history (not done here).
D4  Ownership of the per-family allow-list below: adding a field is a reviewed
    change (``tests/test_exposure_observation_dedupe.py`` fails until every
    observation/payload field is classified).

Safety argument
---------------
The replay (``project_current``) folds events into per-family state. A repeated
observation with identical stable content, *adjacent* (in replay order) to the
observation it repeats, is a no-op for every fold input except
``last_observed_at``, ``observation_count`` and ``last_observation_id``:
``missing`` re-adds an already active family, ``installed``/``resolved``
discard an already inactive family, ``installed`` with a failed operation
re-adds a failed family. Adjacency is guaranteed by comparing only against the
latest persisted observation of the whole ``current_key`` (not per family or
connection: interleaved sources could otherwise change ``closing_state`` or
re-activate a family) and by requiring the incoming ordering key to be >= the
latest one. ``event_time`` being unknown is part of the stable content because
it flips ``first_detected_at`` to unknown. A flip A -> B -> A therefore keeps
the second A (the latest persisted observation is B).

Classification is allow-list based: a field must be classified ``stable`` or
``volatile``; an observation carrying an unclassified payload field (or an
unknown source family) has no stable digest and is never dropped.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from intelligence.vulnerability.observations import ExposureObservation

EXPOSURE_OBSERVATION_DEDUPE_ENV: Final = "FABRIC_EXPOSURE_OBSERVATION_DEDUPE"
EXPOSURE_OBSERVATION_DEDUPE_MODES: Final = ("off", "shadow", "on")

STABLE: Final = "stable"
VOLATILE: Final = "volatile"

# Every ``ExposureObservation`` dataclass field. ``event_time`` is volatile on
# purpose: it moves per run and is handled by ordering (and by the
# ``event_time is None`` flag, which is stable). ``payload_json`` is handled by
# the payload tables below; ``payload_fingerprint`` is derived from it.
OBSERVATION_FIELD_CLASSIFICATION: Final[Mapping[str, str]] = {
    "observation_id": VOLATILE,
    "current_key": STABLE,
    "contract_version": STABLE,
    "tenant_id": STABLE,
    "connection_id": STABLE,
    "source_family": STABLE,
    "target_id": STABLE,
    "target_kind": STABLE,
    "weakness_id": STABLE,
    "weakness_kind": STABLE,
    "event": STABLE,
    "provider_operation_id": STABLE,
    "provider_status": STABLE,
    "operation_succeeded": STABLE,
    "event_time": VOLATILE,
    "event_time_quality": STABLE,
    "source_sequence": VOLATILE,
    "source_generation": VOLATILE,
    "ingested_at": VOLATILE,
    "run_at": VOLATILE,
    "published_at": VOLATILE,
    "enriched_at": VOLATILE,
    "payload_fingerprint": VOLATILE,
    "payload_json": STABLE,
    "title": STABLE,
}

# Keys ``_identity_payload`` removes before the payload is hashed; classified so
# the silver schema columns are exhaustively covered.
_REMOVED_BY_IDENTITY_PAYLOAD: Final[Mapping[str, str]] = {
    "change_version": VOLATILE,
    "ingested_at": VOLATILE,
    "ingestion_run_id": VOLATILE,
    "published_at": VOLATILE,
    "run_at": VOLATILE,
    "source_generation": VOLATILE,
    "source_sequence": VOLATILE,
    "timestamp": VOLATILE,
}

_SILVER_ENTITY_FIELDS: Final[Mapping[str, str]] = {
    "tenant_id": STABLE,
    "subscription_id": STABLE,
    "resource_id": STABLE,
    "entity_type": STABLE,
    "name": STABLE,
    "resource_type": STABLE,
    "location": STABLE,
    # The canonical raw entity; classified key by key in the nested tables.
    "payload_json": STABLE,
}

# Raw collector entity keys shared by every family (``_base`` in
# ``defender_normalize`` / ``graph_normalize`` plus the connection context).
# ``createdTimestamp`` and ``lastObservedTimestamp`` are the run's ``observed``
# time and move every run.
_NESTED_COMMON: Final[Mapping[str, str]] = {
    "id": STABLE,
    "name": STABLE,
    "displayName": STABLE,
    "entityType": STABLE,
    "tenantId": STABLE,
    "subscriptionId": STABLE,
    "sourceSystem": STABLE,
    "sourceId": STABLE,
    "schemaVersion": STABLE,
    "createdTimestamp": VOLATILE,
    "lastObservedTimestamp": VOLATILE,
    "connection_id": STABLE,
    "connection_name": STABLE,
    "connectionId": STABLE,
    "subscription_connection_id": STABLE,
    "subscriptionConnectionId": STABLE,
    # Connection context stamped on every raw entity. Classified stable on purpose: a change
    # in any of them is kept as a real observation (environment_name flips in ~1% of live pairs).
    "connection_health_status": STABLE,
    "criticality": STABLE,
    "environment_name": STABLE,
}

FAMILY_CLASSES: Final = ("aum", "defender_subassessment", "defender_image")

# Silver row fields per family class (the payload after ``_identity_payload``).
# ``last_assessed_at`` is Defender's ``timeGenerated``/``statusChangeDate``/
# ``publishedTime`` with a fall back to the run's observed time, and is the
# source of ``event_time``: it is the churn. AUM ``last_modified`` is the
# provider's ``lastModifiedDateTime`` (else ``publishedDateTime``, else the run
# time); it is classified stable so a provider-reported change is always kept
# and a row without a provider time (run-time fallback, which also makes
# ``event_time`` unknown) is simply never deduped.
PAYLOAD_FIELD_CLASSIFICATION: Final[Mapping[str, Mapping[str, str]]] = {
    "defender_subassessment": {
        **_SILVER_ENTITY_FIELDS,
        **_REMOVED_BY_IDENTITY_PAYLOAD,
        "target_resource_id": STABLE,
        "assessment_id": STABLE,
        "cve_id": STABLE,
        "severity": STABLE,
        "status": STABLE,
        "recommendation": STABLE,
        "description": STABLE,
        "last_assessed_at": VOLATILE,
        "patchable": STABLE,
        "software_vendor": STABLE,
        "software_name": STABLE,
        "software_version": STABLE,
        "fixed_version": STABLE,
    },
    "defender_image": {
        **_SILVER_ENTITY_FIELDS,
        **_REMOVED_BY_IDENTITY_PAYLOAD,
        "target_resource_id": STABLE,
        "registry_resource_id": STABLE,
        "registry_host": STABLE,
        "repository": STABLE,
        "image_digest": STABLE,
        "image_tags": STABLE,
        "image_uri": STABLE,
        "last_pushed_at": STABLE,
        "status": STABLE,
        "severity": STABLE,
        "critical_count": STABLE,
        "high_count": STABLE,
        "vulnerable_package_count": STABLE,
        "cve_count": STABLE,
        "cve_ids": STABLE,
        "vulnerable_packages": STABLE,
        "recommendation": STABLE,
        "last_assessed_at": VOLATILE,
    },
    "aum": {
        **_SILVER_ENTITY_FIELDS,
        **_REMOVED_BY_IDENTITY_PAYLOAD,
        "target_resource_id": STABLE,
        "connection_id": STABLE,
        "kb_id": STABLE,
        "update_name": STABLE,
        "category": STABLE,
        "severity": STABLE,
        "status": STABLE,
        "last_modified": STABLE,
    },
}

# Keys of the nested canonical raw entity per family class.
NESTED_FIELD_CLASSIFICATION: Final[Mapping[str, Mapping[str, str]]] = {
    "defender_subassessment": {
        **_NESTED_COMMON,
        "targetResourceId": STABLE,
        "assessmentId": STABLE,
        "cveId": STABLE,
        "status": STABLE,
        "severity": STABLE,
        "recommendation": STABLE,
        "description": STABLE,
        "lastAssessedAt": VOLATILE,
        "patchable": STABLE,
        "softwareVendor": STABLE,
        "softwareName": STABLE,
        "softwareVersion": STABLE,
        "fixedVersion": STABLE,
        "resourceType": STABLE,
    },
    "defender_image": {
        **_NESTED_COMMON,
        "targetResourceId": STABLE,
        "registryResourceId": STABLE,
        "registryHost": STABLE,
        "repository": STABLE,
        "imageDigest": STABLE,
        "imageTags": STABLE,
        "imageUri": STABLE,
        "lastPushedAt": STABLE,
        "status": STABLE,
        "severity": STABLE,
        "severityCounts": STABLE,
        "criticalCount": STABLE,
        "highCount": STABLE,
        "vulnerablePackageCount": STABLE,
        "cveCount": STABLE,
        "cveIds": STABLE,
        "vulnerablePackages": STABLE,
        "recommendation": STABLE,
        "lastAssessedAt": VOLATILE,
        "resourceType": STABLE,
    },
    "aum": {
        **_NESTED_COMMON,
        "targetResourceId": STABLE,
        "updateName": STABLE,
        "kbId": STABLE,
        "classifications": STABLE,
        "sourceClassifications": STABLE,
        "msrcSeverity": STABLE,
        "severity": STABLE,
        "sourceFamily": STABLE,
        "provenance": STABLE,
        "rebootBehavior": STABLE,
        "publishedDateTime": STABLE,
        "lastModifiedDateTime": STABLE,
        "properties": STABLE,
        "status": STABLE,
        "canonicalStatus": STABLE,
        "errorDetails": STABLE,
    },
}

_NESTED_PAYLOAD_KEY: Final = "payload_json"


def resolve_exposure_observation_dedupe_mode(
    environ: Mapping[str, str] | None = None,
) -> str:
    environment = os.environ if environ is None else environ
    mode = (
        environment.get(EXPOSURE_OBSERVATION_DEDUPE_ENV, "").strip().lower() or "off"
    )
    if mode not in EXPOSURE_OBSERVATION_DEDUPE_MODES:
        raise ValueError(
            f"{EXPOSURE_OBSERVATION_DEDUPE_ENV} must be one of "
            f"{', '.join(EXPOSURE_OBSERVATION_DEDUPE_MODES)}"
        )
    return mode


def family_class(source_family: str) -> str | None:
    """Map a source family onto an allow-list class; unknown families -> None."""
    normalized = str(source_family or "").strip().casefold()
    if normalized.startswith(("azure_update_manager", "aum")):
        return "aum"
    if normalized.startswith("defender_subassessment"):
        return "defender_subassessment"
    if normalized.startswith("defender_image"):
        return "defender_image"
    return None


def _stable_subset(
    values: Mapping[str, Any], classification: Mapping[str, str]
) -> dict[str, Any] | None:
    """Stable entries of ``values``; ``None`` if any key is unclassified."""
    subset: dict[str, Any] = {}
    for key, value in values.items():
        kind = classification.get(key)
        if kind is None:
            return None
        if kind == STABLE:
            subset[key] = value
    return subset


def _canonical(value: object) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
        default=str,
    )


def stable_content_digest(observation: ExposureObservation) -> bytes | None:
    """16-byte digest of the semantic content, or ``None`` (never dedupe).

    Excludes by construction: ``event_time``, ``source_sequence``,
    ``source_generation``, ``ingested_at``, ``run_at``, ``published_at``,
    ``enriched_at``, ``last_assessed_at`` and the nested collector timestamps.
    """
    family = family_class(observation.source_family)
    if family is None:
        return None
    try:
        payload = json.loads(observation.payload_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    nested_raw = payload.get(_NESTED_PAYLOAD_KEY)
    top_level = {k: v for k, v in payload.items() if k != _NESTED_PAYLOAD_KEY}
    nested_stable: dict[str, Any] | None = {}
    if nested_raw not in (None, ""):
        try:
            nested = json.loads(nested_raw) if isinstance(nested_raw, str) else nested_raw
        except json.JSONDecodeError:
            return None
        if not isinstance(nested, dict):
            return None
        nested_stable = _stable_subset(nested, NESTED_FIELD_CLASSIFICATION[family])
    stable_top = _stable_subset(top_level, PAYLOAD_FIELD_CLASSIFICATION[family])
    if stable_top is None or nested_stable is None:
        return None
    material = _canonical(
        [
            family,
            observation.contract_version,
            observation.tenant_id,
            observation.connection_id,
            observation.source_family,
            observation.target_id,
            observation.target_kind,
            observation.weakness_id,
            observation.weakness_kind,
            observation.event,
            observation.provider_operation_id,
            observation.provider_status,
            observation.operation_succeeded,
            observation.event_time is None,
            observation.title,
            stable_top,
            nested_stable,
        ]
    )
    return hashlib.blake2b(material.encode("utf-8"), digest_size=16).digest()


@dataclass(frozen=True)
class DedupeReport:
    """Counts only; never row data."""

    mode: str
    incoming: int
    dropped: int
    kept: int
    families: tuple[str, ...]


@dataclass(frozen=True)
class DedupePlan:
    drop_ids: frozenset[str]
    report: DedupeReport


class ObservationDedupeIndex:
    """Latest persisted ``(ordering key, stable digest)`` per ``current_key``.

    O(keys): one small tuple per key; history rows are never retained.
    """

    __slots__ = ("_latest",)

    def __init__(self) -> None:
        self._latest: dict[str, tuple[tuple[object, ...], bytes | None]] = {}

    def note(self, observation: ExposureObservation) -> None:
        """Fold one visible persisted observation in (digest only for the max)."""
        ordering = observation.ordering_key
        current = self._latest.get(observation.current_key)
        if current is not None and ordering <= current[0]:
            return
        self._latest[observation.current_key] = (
            ordering,
            stable_content_digest(observation),
        )

    def __len__(self) -> int:
        return len(self._latest)

    def plan(
        self,
        observations: Iterable[ExposureObservation],
        *,
        is_known: Callable[[str], bool],
        mode: str,
    ) -> DedupePlan:
        """Decide which new observations are redundant; pure (index untouched).

        Observations already persisted (``is_known``) are never dropped.
        """
        candidates: dict[str, ExposureObservation] = {}
        for observation in observations:
            if not is_known(observation.observation_id):
                candidates.setdefault(observation.observation_id, observation)
        ordered = sorted(candidates.values(), key=lambda item: item.ordering_key)
        overlay: dict[str, tuple[tuple[object, ...], bytes | None]] = {}
        dropped: set[str] = set()
        families: set[str] = set()
        for observation in ordered:
            families.add(observation.evidence_family)
            key = observation.current_key
            ordering = observation.ordering_key
            digest = stable_content_digest(observation)
            latest = overlay.get(key) or self._latest.get(key)
            if (
                latest is not None
                and digest is not None
                and latest[1] == digest
                and ordering >= latest[0]
            ):
                dropped.add(observation.observation_id)
                continue
            if latest is None or ordering > latest[0]:
                overlay[key] = (ordering, digest)
        return DedupePlan(
            drop_ids=frozenset(dropped),
            report=DedupeReport(
                mode=mode,
                incoming=len(ordered),
                dropped=len(dropped),
                kept=len(ordered) - len(dropped),
                families=tuple(sorted(families)),
            ),
        )


def dedupe_log_line(report: DedupeReport) -> str:
    """Sanitized one-line summary: counts and family names only."""
    families = ",".join(report.families) or "none"
    if report.mode == "shadow":
        return (
            f"exposure_dedupe_shadow families={families} incoming={report.incoming} "
            f"would_drop={report.dropped} would_keep={report.kept}"
        )
    return (
        f"exposure_dedupe_{report.mode} families={families} incoming={report.incoming} "
        f"dropped={report.dropped} kept={report.kept}"
    )


__all__ = [
    "EXPOSURE_OBSERVATION_DEDUPE_ENV",
    "EXPOSURE_OBSERVATION_DEDUPE_MODES",
    "FAMILY_CLASSES",
    "NESTED_FIELD_CLASSIFICATION",
    "OBSERVATION_FIELD_CLASSIFICATION",
    "PAYLOAD_FIELD_CLASSIFICATION",
    "STABLE",
    "VOLATILE",
    "DedupePlan",
    "DedupeReport",
    "ObservationDedupeIndex",
    "dedupe_log_line",
    "family_class",
    "resolve_exposure_observation_dedupe_mode",
    "stable_content_digest",
]
