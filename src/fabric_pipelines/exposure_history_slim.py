"""Single-pass, bounded temporal Exposure history (the ``slim`` replay path).

The legacy path keeps every visible observation as a 30-key dict, validates it
two or three times per run and hands the whole history to Gold and to the
checkpoint. This module folds the same persisted history once, streaming:

* each persisted row is validated exactly once (``from_dict`` →
  ``validate_integrity``) and reduced to a small tuple holding only what the
  replay reads;
* the unchanged ``project_current`` fold runs over stand-in objects built from
  those tuples, so replay semantics cannot drift from the legacy algorithm;
* Gold provenance is reduced on the fly into an O(keys)
  :class:`ExposureProvenanceIndex` instead of retaining history rows.

``FABRIC_EXPOSURE_HISTORY_MODE`` selects ``legacy`` (default), ``slim`` or
``shadow`` (runs both, publishes legacy, fails on any difference).
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from fabric_pipelines.exposure_observation_dedupe import (
    DedupeReport,
    ObservationDedupeIndex,
)
from fabric_pipelines.vulnerability_pipeline import (
    EXPOSURE_CURRENT_TABLE,
    EXPOSURE_OBSERVATIONS_TABLE,
    OBSERVATION_HISTORY_COLUMNS,
    _current_fabric_row,
    _current_snapshot_observations,
    _observation_fabric_row,
    _validate_temporal_rows,
)
from intelligence.vulnerability.exposure_projection import (
    EXPOSURE_GOLD_TABLES,
    ExposureGoldProjection,
    ExposureTemporalProjection,
    project_exposure_gold,
    reconcile_exposure_gold,
)
from intelligence.vulnerability.exposure_provenance import (
    ExposureProvenanceIndex,
    history_input_digest,
    identity_digest,
)
from intelligence.vulnerability.observations import (
    ExposureObservation,
)
from intelligence.vulnerability.projector import project_current

EXPOSURE_HISTORY_MODE_ENV: Final = "FABRIC_EXPOSURE_HISTORY_MODE"
EXPOSURE_HISTORY_MODES: Final = ("legacy", "slim", "shadow")
# run_at/published_at are neither validated, hashed into identity nor read by
# the replay or Gold; everything else is needed to validate a row once.
SLIM_HISTORY_COLUMNS: Final = tuple(
    column
    for column in OBSERVATION_HISTORY_COLUMNS
    if column not in {"run_at", "published_at"}
)


class ExposureHistoryShadowMismatch(RuntimeError):
    """Raised when the slim result differs from the legacy result.

    The message names the first differing table and a digest of the differing
    key; it never contains row data.
    """


def resolve_exposure_history_mode(environ: Mapping[str, str] | None = None) -> str:
    environment = os.environ if environ is None else environ
    mode = environment.get(EXPOSURE_HISTORY_MODE_ENV, "").strip().lower() or "legacy"
    if mode not in EXPOSURE_HISTORY_MODES:
        raise ValueError(
            f"{EXPOSURE_HISTORY_MODE_ENV} must be one of "
            f"{', '.join(EXPOSURE_HISTORY_MODES)}"
        )
    return mode


class _ReplayObservation:
    """Stand-in exposing only what ``project_current`` and the AUM filter read."""

    __slots__ = (
        "connection_id",
        "current_key",
        "event",
        "event_time",
        "evidence_family",
        "ingested_at",
        "observation_id",
        "operation_succeeded",
        "source_family",
        "source_generation",
        "source_sequence",
        "target_id",
        "target_kind",
        "tenant_id",
        "weakness_id",
        "weakness_kind",
    )

    @property
    def event_time_is_unknown(self) -> bool:
        return self.event_time is None

    @property
    def ordering_key(self) -> tuple[object, ...]:
        return ExposureObservation.ordering_key.fget(self)  # type: ignore[attr-defined,misc]

    def validate_integrity(self) -> None:
        """Rows were validated once, when they entered the history."""

    def canonical_json(self) -> str:
        return self.observation_id


def _replay_observation(current_key: str, row: tuple) -> _ReplayObservation:
    stand_in = _ReplayObservation()
    stand_in.current_key = current_key
    (
        stand_in.observation_id,
        stand_in.event,
        stand_in.event_time,
        stand_in.operation_succeeded,
        stand_in.source_sequence,
        stand_in.source_generation,
        stand_in.ingested_at,
        stand_in.source_family,
        stand_in.evidence_family,
        stand_in.connection_id,
        identity,
    ) = row
    (
        stand_in.tenant_id,
        stand_in.target_id,
        stand_in.target_kind,
        stand_in.weakness_id,
        stand_in.weakness_kind,
    ) = identity
    return stand_in


class _UnionIds:
    """Membership over persisted-visible and incoming ids without copying."""

    __slots__ = ("_first", "_second")

    def __init__(self, first: set[str], second: Mapping[str, Any]) -> None:
        self._first = first
        self._second = second

    def __contains__(self, value: object) -> bool:
        return value in self._first or value in self._second


@dataclass
class SlimExposureHistory:
    """Streaming fold of the persisted append-only observation history."""

    generation_id: str
    visible_until: str | None = None
    provenance: ExposureProvenanceIndex = field(init=False)
    by_key: dict[str, list[tuple]] = field(default_factory=dict)
    known_digests: dict[str, bytes] = field(default_factory=dict)
    visible_ids: set[str] = field(default_factory=set)
    visible_count: int = 0
    known_count: int = 0
    # Latest stable digest per key; only built when observation dedupe is on.
    dedupe: ObservationDedupeIndex | None = None
    _first_visible_digest: dict[str, bytes] = field(default_factory=dict, repr=False)
    _strings: dict[str, str] = field(default_factory=dict, repr=False)
    _identities: dict[tuple, tuple] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.provenance = ExposureProvenanceIndex(self.generation_id)

    def add(self, row: Mapping[str, Any]) -> None:
        """Validate one persisted row once and fold it into the history."""
        visible = (
            self.visible_until is None
            or str(row.get("ingested_at") or "") <= self.visible_until
        )
        observation = ExposureObservation.from_dict(row)
        digest = identity_digest(observation)
        observation_id = observation.observation_id
        previous = self.known_digests.get(observation_id)
        first_visible: bytes | None = None
        if observation_id in self.visible_ids:
            first_visible = self._first_visible_digest.get(observation_id)
            if first_visible is None:
                # ``known_digests`` still holds the first visible digest here.
                first_visible = previous
                if digest != previous:
                    self._first_visible_digest[observation_id] = previous  # type: ignore[assignment]
        self.known_digests[observation_id] = digest
        self.known_count += 1
        if not visible:
            return
        self.visible_count += 1
        if first_visible is not None:
            if first_visible != digest:
                raise ValueError(
                    "Conflicting immutable observation content for "
                    f"{observation_id}"
                )
            return
        self.visible_ids.add(observation_id)
        self._index(observation, digest)

    def add_batches(self, batches: Iterable[Iterable[Mapping[str, Any]]]) -> None:
        for batch in batches:
            for row in batch:
                self.add(row)

    def _index(self, observation: ExposureObservation, digest: bytes) -> None:
        identity = (
            observation.tenant_id,
            observation.target_id,
            observation.target_kind,
            observation.weakness_id,
            observation.weakness_kind,
        )
        identity = self._identities.setdefault(identity, identity)
        intern = self._strings.setdefault
        # Only the small retained fields are interned; payloads and other
        # per-row strings are never kept.
        self.by_key.setdefault(observation.current_key, []).append(
            (
                observation.observation_id,
                intern(observation.event, observation.event),
                observation.event_time,
                observation.operation_succeeded,
                intern(observation.source_sequence, observation.source_sequence),
                intern(observation.source_generation, observation.source_generation),
                intern(observation.ingested_at, observation.ingested_at),
                intern(observation.source_family, observation.source_family),
                intern(observation.evidence_family, observation.evidence_family),
                intern(observation.connection_id, observation.connection_id),
                identity,
            )
        )
        self.provenance.add_history_digest(history_input_digest(observation, digest))
        self.provenance.add_observation(observation)
        if self.dedupe is not None:
            self.dedupe.note(observation)


def load_slim_exposure_history(
    batches: Iterable[Iterable[Mapping[str, Any]]],
    *,
    generation_id: str,
    visible_until: str | None = None,
    observation_dedupe: str = "off",
) -> SlimExposureHistory:
    """Stream persisted observation batches into a slim, validated history."""
    history = SlimExposureHistory(
        generation_id=generation_id,
        visible_until=visible_until,
        dedupe=None if observation_dedupe == "off" else ObservationDedupeIndex(),
    )
    history.add_batches(batches)
    return history


@dataclass(frozen=True)
class SlimTemporalExposureMaterialization:
    """Validated temporal rows plus the O(keys) Gold provenance index."""

    observation_rows: tuple[dict[str, Any], ...]
    current_rows: tuple[dict[str, Any], ...]
    provenance: ExposureProvenanceIndex
    dedupe: DedupeReport | None = None

    def write_tables(
        self,
        *,
        copy_rows: bool = True,
    ) -> dict[str, list[dict[str, Any]]]:
        if not copy_rows:
            return {
                EXPOSURE_OBSERVATIONS_TABLE: list(self.observation_rows),
                EXPOSURE_CURRENT_TABLE: list(self.current_rows),
            }
        return {
            EXPOSURE_OBSERVATIONS_TABLE: [dict(row) for row in self.observation_rows],
            EXPOSURE_CURRENT_TABLE: [dict(row) for row in self.current_rows],
        }


def materialize_temporal_exposure_tables_slim(
    projection: ExposureTemporalProjection,
    *,
    history: SlimExposureHistory,
    stage_callback: Callable[[str, str, int], None] | None = None,
    observation_dedupe: str = "off",
) -> SlimTemporalExposureMaterialization:
    """Slim equivalent of ``materialize_temporal_exposure_tables``.

    Produces the same ``observation_rows`` and ``current_rows`` and the same
    stage callbacks; Gold's history input is the provenance index instead of
    ``all_observation_rows``.

    ``observation_dedupe`` (``off`` | ``shadow`` | ``on``) is documented in
    ``fabric_pipelines.exposure_observation_dedupe``; ``off`` is unchanged.
    """
    if projection.generation_id != history.generation_id:
        raise ValueError("Slim history was built for a different generation")
    dedupe_plan = None
    if observation_dedupe != "off":
        if history.dedupe is None:
            raise ValueError("Observation dedupe requires a history with a dedupe index")
        dedupe_plan = history.dedupe.plan(
            projection.observations,
            is_known=lambda observation_id: (
                observation_id in history.visible_ids
                or observation_id in history.known_digests
            ),
            mode=observation_dedupe,
        )
    drop_ids = (
        dedupe_plan.drop_ids
        if dedupe_plan is not None and observation_dedupe == "on"
        else frozenset()
    )
    if stage_callback is not None:
        stage_callback("temporal_observation_combination", "started", 0)
    incoming: list[tuple[ExposureObservation, bytes]] = []
    incoming_rows: dict[str, ExposureObservation] = {}
    for observation in projection.observations:
        observation.validate_integrity()
        digest = identity_digest(observation)
        incoming.append((observation, digest))
        previous = None
        if observation.observation_id in incoming_rows:
            previous = identity_digest(incoming_rows[observation.observation_id])
        elif observation.observation_id in history.visible_ids:
            previous = history._first_visible_digest.get(
                observation.observation_id,
                history.known_digests[observation.observation_id],
            )
        if previous is not None:
            if previous != digest:
                raise ValueError(
                    "Conflicting immutable observation content for "
                    f"{observation.observation_id}"
                )
            continue
        if observation.observation_id in drop_ids:
            continue
        incoming_rows[observation.observation_id] = observation
        history._index(observation, digest)
    combined_ids = _UnionIds(history.visible_ids, incoming_rows)
    if stage_callback is not None:
        stage_callback(
            "temporal_observation_combination",
            "completed",
            len(history.visible_ids) + len(incoming_rows),
        )
        stage_callback("temporal_current_projection", "started", 0)
    current_rows_list: list[dict[str, Any]] = []
    by_key = history.by_key
    for current_key in sorted(by_key):
        selected = _current_snapshot_observations(
            tuple(  # type: ignore[arg-type]
                _replay_observation(current_key, row) for row in by_key.pop(current_key)
            ),
            projection,
        )
        if not selected:
            continue
        current = project_current(selected, generation_id=projection.generation_id)  # type: ignore[arg-type]
        projected_at = max(observation.ingested_at for observation in selected)
        current_rows_list.append(_current_fabric_row(current, projected_at=projected_at))
    current_rows = tuple(current_rows_list)
    if stage_callback is not None:
        stage_callback("temporal_current_projection", "completed", len(current_rows))
        stage_callback("temporal_immutable_checks", "started", 0)
    for observation, digest in incoming:
        previous_digest = history.known_digests.get(observation.observation_id)
        if previous_digest is not None and previous_digest != digest:
            raise ValueError(
                "Conflicting immutable observation content for "
                f"{observation.observation_id}"
            )
    if stage_callback is not None:
        stage_callback("temporal_immutable_checks", "completed", history.known_count)
    observation_rows = tuple(
        _observation_fabric_row(incoming_rows[observation_id])
        for observation_id in sorted(incoming_rows)
        if observation_id not in history.known_digests
    )
    _validate_temporal_rows(list(observation_rows), list(current_rows), combined_ids)  # type: ignore[arg-type]
    return SlimTemporalExposureMaterialization(
        observation_rows=observation_rows,
        current_rows=current_rows,
        provenance=history.provenance.freeze(),
        dedupe=None if dedupe_plan is None else dedupe_plan.report,
    )


def _key_digest(*parts: object) -> str:
    material = json.dumps([str(part) for part in parts], separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def _row_digest(row: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            dict(row), sort_keys=True, separators=(",", ":"), default=str
        ).encode("utf-8")
    ).hexdigest()


def _compare_keyed(
    label: str,
    legacy: Mapping[str, str],
    slim: Mapping[str, str],
) -> None:
    if legacy == slim:
        return
    only_legacy = sorted(set(legacy) - set(slim))
    only_slim = sorted(set(slim) - set(legacy))
    changed = sorted(key for key in set(legacy) & set(slim) if legacy[key] != slim[key])
    first = (only_legacy or only_slim or changed)[0]
    raise ExposureHistoryShadowMismatch(
        f"Exposure history shadow mismatch in {label}: "
        f"{len(only_legacy)} legacy-only, {len(only_slim)} slim-only, "
        f"{len(changed)} changed keys; first differing key digest "
        f"{_key_digest(first)}"
    )


def assert_slim_matches_legacy_temporal(
    legacy_observation_rows: Iterable[Mapping[str, Any]],
    legacy_current_rows: Iterable[Mapping[str, Any]],
    slim: SlimTemporalExposureMaterialization,
) -> None:
    """Fail unless the slim temporal tables equal the legacy tables."""
    _compare_keyed(
        EXPOSURE_CURRENT_TABLE,
        {str(row["current_key"]): _row_digest(row) for row in legacy_current_rows},
        {str(row["current_key"]): _row_digest(row) for row in slim.current_rows},
    )
    _compare_keyed(
        EXPOSURE_OBSERVATIONS_TABLE,
        {str(row["observation_id"]): _row_digest(row) for row in legacy_observation_rows},
        {str(row["observation_id"]): _row_digest(row) for row in slim.observation_rows},
    )


_GOLD_IDENTITY_FIELDS: Final = {
    "gold_exposure_facts": "fact_id",
    "gold_exposure_dimensions": "dimension_key",
    "gold_exposure_facets": "facet_key",
    "gold_exposure_summaries": "summary_key",
    "gold_exposure_evidence": "evidence_id",
}


def assert_slim_matches_legacy_gold(
    legacy: ExposureGoldProjection,
    slim: ExposureGoldProjection,
) -> None:
    """Fail unless every serving table and the reconciliation manifest match."""
    legacy_tables = legacy.as_tables()
    slim_tables = slim.as_tables()
    for table_name in EXPOSURE_GOLD_TABLES:
        identity = _GOLD_IDENTITY_FIELDS[table_name]
        _compare_keyed(
            table_name,
            {str(row[identity]): _row_digest(row) for row in legacy_tables[table_name]},
            {str(row[identity]): _row_digest(row) for row in slim_tables[table_name]},
        )
    if _row_digest(legacy.reconciliation) != _row_digest(slim.reconciliation):
        raise ExposureHistoryShadowMismatch(
            "Exposure history shadow mismatch in the Gold projection reconciliation"
        )


def assert_shadow_gold_matches(
    datasets: Mapping[str, Iterable[Mapping[str, Any]]],
    provenance: ExposureProvenanceIndex,
    *,
    generation_id: str,
    projected_at: str,
) -> None:
    """Project Gold from full history and from the index; fail on any difference.

    ``datasets`` carries the full ``silver_exposure_observations`` history the
    legacy algorithm needs. Nothing is published from the slim result.
    """
    legacy = project_exposure_gold(
        datasets, generation_id=generation_id, projected_at=projected_at
    )
    slim = project_exposure_gold(
        datasets,
        generation_id=generation_id,
        projected_at=projected_at,
        provenance_index=provenance,
    )
    assert_slim_matches_legacy_gold(legacy, slim)
    legacy_manifest = reconcile_exposure_gold(datasets, legacy)
    slim_manifest = reconcile_exposure_gold(datasets, slim, provenance)
    if _row_digest(legacy_manifest) != _row_digest(slim_manifest):
        raise ExposureHistoryShadowMismatch(
            "Exposure history shadow mismatch in the Gold reconciliation manifest"
        )


__all__ = [
    "EXPOSURE_HISTORY_MODES",
    "EXPOSURE_HISTORY_MODE_ENV",
    "SLIM_HISTORY_COLUMNS",
    "ExposureHistoryShadowMismatch",
    "SlimExposureHistory",
    "SlimTemporalExposureMaterialization",
    "assert_shadow_gold_matches",
    "assert_slim_matches_legacy_gold",
    "assert_slim_matches_legacy_temporal",
    "load_slim_exposure_history",
    "materialize_temporal_exposure_tables_slim",
    "resolve_exposure_history_mode",
]
