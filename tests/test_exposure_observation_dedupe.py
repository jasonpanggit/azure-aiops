"""Observation dedupe (always on): allow-list, decision rule and differential
equivalence against the full-history oracle without dedupe."""

from __future__ import annotations

import json
import logging
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from exposure_history_slim_support import (
    GENERATION,
    iso,
    observation,
    projection_of,
    run_legacy,
    run_slim,
)
from test_exposure_history_resume import GOLD_TABLES, _Lake

from fabric.dataset_mapper import (
    _container_image_exposure_row,
    _defender_finding_row,
    _patch_finding_row,
    temporal_products_from_legacy,
)
from fabric.schema_registry import schema_for
from fabric_pipelines.exposure_observation_dedupe import (
    NESTED_FIELD_CLASSIFICATION,
    OBSERVATION_FIELD_CLASSIFICATION,
    PAYLOAD_FIELD_CLASSIFICATION,
    STABLE,
    VOLATILE,
    ObservationDedupeIndex,
    dedupe_log_line,
    family_class,
    stable_content_digest,
)
from intelligence.vulnerability.observations import ExposureObservation
from onboarding.defender_normalize import (
    normalize_container_image_exposure,
    normalize_vulnerability_subassessments,
)
from onboarding.graph_normalize import _patch_assessment_detail, _patch_installation

Runner = Callable[..., tuple[Any, ...]]
RUNNERS: dict[str, Runner] = {"legacy": run_legacy, "slim": run_slim}

# Columns of gold_exposure_current that must be identical with and without
# dedupe, and the ones that are expected to move (design D1/D2).
EXPECTED_CURRENT_DIFF = {
    "observation_count",
    "last_observed_at",
    "last_observation_id",
    "change_version",
    "timestamp",
}
EXPECTED_FACT_DIFF = {"source_observation_id", "source_generation_id"}


# --------------------------------------------------------------------------- #
# Allow-list completeness and the verified volatile fields
# --------------------------------------------------------------------------- #

OBSERVED_1 = "2026-09-01T00:00:00Z"
OBSERVED_2 = "2026-09-02T00:00:00Z"
VM = "/subscriptions/sub-1/resourceGroups/rg-1/providers/Microsoft.Compute/virtualMachines/vm-1"
REGISTRY = (
    "/subscriptions/sub1/resourceGroups/rg1/providers/Microsoft.ContainerRegistry"
    "/registries/acr1"
)
IMAGE = f"{REGISTRY}/securityentitydata/repositories-api-images-sha256:abc123"


def _sub_assessment(**overrides: Any) -> dict[str, Any]:
    properties = {
        "status": {"code": "Unhealthy"},
        "description": "desc",
        "remediation": "fix",
        "resourceDetails": {"Source": "Azure", "Id": VM},
        "additionalData": {
            "cveId": "CVE-2026-0001",
            "softwareName": "OpenSSL",
            "patchable": True,
        },
        **overrides,
    }
    return {
        "id": "/subscriptions/sub-1/providers/Microsoft.Security/assessments/a-1/subAssessments/s-1",
        "name": "s-1",
        "subscriptionId": "sub-1",
        "tenantId": "tenant-1",
        "properties": properties,
    }


def _image_row(cve: str = "CVE-2026-1001", severity: str = "High") -> dict[str, Any]:
    return {
        "id": f"{IMAGE}/providers/Microsoft.Security/assessments/openssl",
        "name": "openssl",
        "subscriptionId": "sub1",
        "tenantId": "tenant1",
        "properties": {
            "displayName": "Update openssl",
            "resourceAdditionalData": json.dumps(
                {
                    "RepositoryDetails": {"RepositoryName": "api", "RegistryHost": "acr1.azurecr.io"},
                    "ImageUri": "acr1.azurecr.io/api@sha256:abc123",
                    "Digest": "sha256:abc123",
                    "Tags": ["v1"],
                }
            ),
            "resourceDetails": {"ResourceProvider": "acr", "ResourceType": ".containerimage", "Id": IMAGE},
            "status": {"code": "Unhealthy"},
            "additionalData": {
                "SoftwareName": "openssl",
                "CvesDetails": json.dumps([{"CveId": cve, "Severity": severity}]),
            },
        },
    }


def _aum_row(kind: str, *, classification: str = "Security", state: str = "Installed") -> dict[str, Any]:
    segment = "softwarePatches" if kind == "missing" else "patchInstallationResults"
    results = "patchAssessmentResults" if kind == "missing" else "patchInstallationResults"
    return {
        "id": f"{VM}/providers/Microsoft.Compute/{results}/latest/{segment}/KB5001",
        "name": "KB5001",
        "subscriptionId": "sub-1",
        "tenantId": "tenant-1",
        "properties": {
            "kbId": "5001",
            "patchName": "Security update",
            "classifications": [classification],
            "publishedDateTime": "2026-08-01T00:00:00Z",
            "rebootBehavior": "CanRequestReboot",
            "installationState": state,
        },
    }


def _observations(silver: dict[str, list[dict[str, Any]]], observed: str, run: str) -> list[ExposureObservation]:
    projection = temporal_products_from_legacy(silver, generation_id=run, ingested_at=observed)
    assert projection.observations
    return list(projection.observations)


def _defender(observed: str, **overrides: Any) -> list[ExposureObservation]:
    entities = normalize_vulnerability_subassessments(_sub_assessment(**overrides), observed)
    silver = [_defender_finding_row(entity, observed) for entity in entities]
    return _observations({"silver_defender_findings": silver}, observed, observed)


def _image(observed: str, **kwargs: Any) -> list[ExposureObservation]:
    entities = normalize_container_image_exposure([_image_row(**kwargs)], observed)
    silver = [_container_image_exposure_row(entity, observed) for entity in entities]
    return _observations({"silver_container_image_exposure": silver}, observed, observed)


def _aum(observed: str, kind: str, **kwargs: Any) -> list[ExposureObservation]:
    builder = _patch_assessment_detail if kind == "missing" else _patch_installation
    entity = builder(_aum_row(kind, **kwargs), observed)
    assert entity is not None
    status = "missing" if kind == "missing" else "installed"
    silver = [_patch_finding_row(entity, observed, status=status)]
    return _observations({"silver_patch_findings": silver}, observed, observed)


def test_observation_fields_are_all_classified() -> None:
    assert set(OBSERVATION_FIELD_CLASSIFICATION) == set(ExposureObservation.__dataclass_fields__)
    assert set(OBSERVATION_FIELD_CLASSIFICATION.values()) <= {STABLE, VOLATILE}


@pytest.mark.parametrize(
    ("family", "table"),
    [
        ("defender_subassessment", "silver_defender_findings"),
        ("defender_image", "silver_container_image_exposure"),
        ("aum", "silver_patch_findings"),
    ],
)
def test_every_silver_payload_column_is_classified(family: str, table: str) -> None:
    columns = set(schema_for(table).names)
    classification = PAYLOAD_FIELD_CLASSIFICATION[family]
    assert columns <= set(classification), sorted(columns - set(classification))
    assert set(classification.values()) <= {STABLE, VOLATILE}


@pytest.mark.parametrize(
    "build",
    [
        lambda: _defender(OBSERVED_1),
        lambda: _image(OBSERVED_1),
        lambda: _aum(OBSERVED_1, "missing"),
        lambda: _aum(OBSERVED_1, "installation"),
    ],
    ids=["defender_subassessment", "defender_image", "aum_missing", "aum_installation"],
)
def test_every_real_payload_and_nested_collector_key_is_classified(build) -> None:
    for item in build():
        family = family_class(item.source_family)
        assert family is not None
        payload = json.loads(item.payload_json)
        assert set(payload) <= set(PAYLOAD_FIELD_CLASSIFICATION[family]), sorted(
            set(payload) - set(PAYLOAD_FIELD_CLASSIFICATION[family])
        )
        nested = json.loads(payload["payload_json"])
        assert set(nested) <= set(NESTED_FIELD_CLASSIFICATION[family]), sorted(
            set(nested) - set(NESTED_FIELD_CLASSIFICATION[family])
        )
        assert stable_content_digest(item) is not None


@pytest.mark.parametrize(
    "build",
    [
        lambda observed: _defender(observed),
        lambda observed: _image(observed),
        lambda observed: _aum(observed, "missing"),
        lambda observed: _aum(observed, "installation"),
    ],
    ids=["defender_subassessment", "defender_image", "aum_missing", "aum_installation"],
)
def test_run_metadata_moves_identity_but_not_stable_content(build) -> None:
    """Real normalizer output for two runs: only volatile fields differ."""
    first = build(OBSERVED_1)
    second = build(OBSERVED_2)
    assert len(first) == len(second) > 0
    for before, after in zip(first, second, strict=True):
        assert before.current_key == after.current_key
        assert stable_content_digest(before) == stable_content_digest(after)
    # The fallback-to-run-time Defender and AUM rows mint a new id every run
    # (this is the churn), which is exactly what dedupe suppresses.
    moved = [b.observation_id != a.observation_id for b, a in zip(first, second, strict=True)]
    assert any(moved)


def test_defender_volatile_fields_are_the_ones_that_move() -> None:
    """``last_assessed_at`` follows the run when the provider sends no time."""
    first, second = _defender(OBSERVED_1)[0], _defender(OBSERVED_2)[0]
    p1, p2 = json.loads(first.payload_json), json.loads(second.payload_json)
    differing = {key for key in p1 if p1[key] != p2[key]}
    assert differing == {"last_assessed_at", "payload_json"}
    n1, n2 = json.loads(p1["payload_json"]), json.loads(p2["payload_json"])
    assert {key for key in n1 if n1[key] != n2[key]} == {
        "createdTimestamp",
        "lastObservedTimestamp",
        "lastAssessedAt",
    }
    assert first.event_time != second.event_time


@pytest.mark.parametrize(
    "change",
    [
        {"description": "other"},
        {"remediation": "other fix"},
        {"additionalData": {"cveId": "CVE-2026-0001", "softwareName": "OpenSSL", "patchable": False}},
        {"additionalData": {"cveId": "CVE-2026-0001", "softwareDetails": {"productName": "Other", "fixedVersion": "2"}}},
    ],
)
def test_a_real_defender_change_changes_the_stable_digest(change: dict[str, Any]) -> None:
    base = _defender(OBSERVED_1)
    changed = _defender(OBSERVED_2, **change)
    assert stable_content_digest(base[0]) != stable_content_digest(changed[0])


def test_real_image_and_aum_changes_change_the_stable_digest() -> None:
    assert stable_content_digest(_image(OBSERVED_1)[0]) != stable_content_digest(
        _image(OBSERVED_2, severity="Critical")[0]
    )
    assert stable_content_digest(_aum(OBSERVED_1, "missing")[0]) != stable_content_digest(
        _aum(OBSERVED_2, "missing", classification="Critical")[0]
    )
    assert stable_content_digest(_aum(OBSERVED_1, "installation")[0]) != stable_content_digest(
        _aum(OBSERVED_2, "installation", state="Failed")[0]
    )


def test_unknown_family_and_unclassified_fields_are_never_deduped() -> None:
    known = observation(1, event_time=iso(1), ingested_at=iso(1), payload=_payload("High"))
    assert stable_content_digest(known) is not None
    other = observation(
        1, family="Other-Provider", event_time=iso(1), ingested_at=iso(1), payload=_payload("High")
    )
    assert stable_content_digest(other) is None
    unclassified = observation(
        1, event_time=iso(1), ingested_at=iso(1), payload={**_payload("High"), "brand_new": 1}
    )
    assert stable_content_digest(unclassified) is None
    nested_unknown = observation(
        1,
        event_time=iso(1),
        ingested_at=iso(1),
        payload=_payload("High", nested_extra={"brandNew": 1}),
    )
    assert stable_content_digest(nested_unknown) is None
    unparsable = observation(
        1, event_time=iso(1), ingested_at=iso(1), payload={"payload_json": "{not json"}
    )
    assert stable_content_digest(unparsable) is None


def test_unknown_event_time_is_stable_content() -> None:
    known = observation(1, event_time=iso(1), ingested_at=iso(1), payload=_payload("High"), operation="op")
    unknown = observation(1, event_time=None, ingested_at=iso(1), payload=_payload("High"), operation="op")
    assert stable_content_digest(known) != stable_content_digest(unknown)


# --------------------------------------------------------------------------- #
# Decision rule
# --------------------------------------------------------------------------- #


def _payload(severity: str, *, assessed: str = "x", nested_extra: dict[str, Any] | None = None) -> dict[str, Any]:
    nested = {
        "id": "a",
        "severity": severity,
        "lastAssessedAt": assessed,
        "lastObservedTimestamp": assessed,
        "createdTimestamp": assessed,
        **(nested_extra or {}),
    }
    return {
        "tenant_id": "tenant-a",
        "severity": severity,
        "status": "Unhealthy",
        "recommendation": "rec",
        "last_assessed_at": assessed,
        "payload_json": json.dumps(nested, sort_keys=True),
    }


def _obs(
    key: int,
    day: float,
    *,
    severity: str = "High",
    event: str = "missing",
    family: str = "defender_subassessment",
    connection: str = "conn-a",
    run: int | None = None,
    operation: str | None = None,
    event_time: str | None | bool = True,
    succeeded: bool | None = None,
    sequence: str | None = None,
) -> ExposureObservation:
    return observation(
        key,
        family=family,
        event=event,
        event_time=iso(day) if event_time is True else (event_time or None),
        ingested_at=iso(day if run is None else run),
        generation=f"g-{run if run is not None else day}",
        connection=connection,
        sequence=str(day) if sequence is None else sequence,
        succeeded=succeeded,
        payload=_payload(severity, assessed=iso(day)),
        operation=operation or f"op-{key}",
    )


def _plan(persisted: list[ExposureObservation], incoming: list[ExposureObservation]):
    index = ObservationDedupeIndex()
    for item in persisted:
        index.note(item)
    known = {item.observation_id for item in persisted}
    return index.plan(incoming, is_known=known.__contains__)


def test_unchanged_reobservations_are_dropped_including_inside_one_batch() -> None:
    persisted = [_obs(1, 1)]
    incoming = [_obs(1, 2), _obs(1, 3), _obs(2, 3)]
    plan = _plan(persisted, incoming)
    assert plan.drop_ids == {incoming[0].observation_id, incoming[1].observation_id}
    assert (plan.report.incoming, plan.report.dropped, plan.report.kept) == (3, 2, 1)
    assert plan.report.families == ("defender",)


def test_state_flips_and_reintroduction_are_never_dropped() -> None:
    a1 = _obs(1, 1)
    resolved = _obs(1, 2, event="resolved", succeeded=True)
    a2 = _obs(1, 3)
    plan = _plan([a1, resolved], [a2])
    assert plan.drop_ids == frozenset()
    # Same content as the last persisted observation is dropped, but only the
    # latest persisted observation is compared (A, B, A is kept, A, A is not).
    assert _plan([a1, resolved, a2], [_obs(1, 4)]).drop_ids == {_obs(1, 4).observation_id}
    assert _plan([a1], [_obs(1, 2, severity="Critical")]).drop_ids == frozenset()


def test_older_or_equal_stable_content_from_other_sources_is_kept() -> None:
    persisted = [_obs(1, 5)]
    # Out of order: older than the latest persisted observation.
    assert _plan(persisted, [_obs(1, 2)]).drop_ids == frozenset()
    # Interleaved source: the latest observation of the key is another family
    # or connection, so a repeat of an older one must not be dropped.
    other = _obs(1, 6, connection="conn-b", operation="op-1")
    assert _plan([_obs(1, 5), other], [_obs(1, 7)]).drop_ids == frozenset()
    other_family = _obs(1, 6, family="azure_update_manager_missing", severity="High")
    assert _plan([_obs(1, 5), other_family], [_obs(1, 7)]).drop_ids == frozenset()


def test_known_and_unclassifiable_observations_are_never_dropped() -> None:
    persisted = [_obs(1, 1)]
    index = ObservationDedupeIndex()
    index.note(persisted[0])
    repeat = _obs(1, 2)
    assert index.plan([repeat], is_known={repeat.observation_id}.__contains__).drop_ids == frozenset()
    unknown = observation(1, family="Other-Provider", event_time=iso(3), ingested_at=iso(3), payload=_payload("High"))
    assert _plan([unknown], [observation(1, family="Other-Provider", event_time=iso(4), ingested_at=iso(4), payload=_payload("High"))]).drop_ids == frozenset()


def test_log_line_is_counts_and_family_names_only() -> None:
    plan = _plan([_obs(1, 1)], [_obs(1, 2), _obs(2, 2)])
    assert dedupe_log_line(plan.report) == (
        "exposure_dedupe families=defender incoming=2 dropped=1 kept=1"
    )


# --------------------------------------------------------------------------- #
# Multi-run differential: no dedupe (oracle) vs dedupe (oracle and slim paths)
# --------------------------------------------------------------------------- #

FAMILIES = ("defender_subassessment", "defender_image", "azure_update_manager_missing")
STATES = (
    ("missing", None, "High"),
    ("missing", None, "Critical"),
    ("resolved", True, "High"),
    ("installed", True, "High"),
    ("installed", False, "High"),
)


def _history_scenario(seed: int, runs: int = 14, keys: int = 14) -> list[list[ExposureObservation]]:
    """Per-run incoming observations with churn, flips, gaps, ties, families."""
    rnd = random.Random(seed)
    key_state = {key: rnd.choice(STATES) for key in range(keys)}
    key_families = {key: rnd.sample(FAMILIES, k=rnd.choice([1, 1, 2])) for key in range(keys)}
    out: list[list[ExposureObservation]] = []
    for run in range(runs):
        day = 10.0 + run * 3
        incoming: list[ExposureObservation] = []
        for key in range(keys):
            if rnd.random() < 0.15:
                continue  # disappearance; reappears later with the same content
            if rnd.random() < 0.25:
                key_state[key] = rnd.choice(STATES)
            event, succeeded, severity = key_state[key]
            for family in key_families[key]:
                if rnd.random() < 0.8:
                    # Moving provider time with unchanged semantic content. The
                    # sequence is unique per source so Gold provenance is never
                    # ambiguous (a pre-existing constraint, also true with dedupe off).
                    connection = rnd.choice(["conn-a", "conn-a", "Conn-B"])
                    params: dict[str, Any] = {
                        "severity": severity,
                        "event": event,
                        "family": family,
                        "connection": connection,
                        "run": run + 20,
                        "succeeded": succeeded,
                        "sequence": f"{day}-{FAMILIES.index(family)}-{connection.casefold()}",
                        "event_time": None if rnd.random() < 0.05 else True,
                    }
                    when = day + rnd.choice([0.0, 0.5])
                    incoming.append(_obs(key, when, **params))
                    if rnd.random() < 0.1:
                        # Tie: same time, source and content; only the operation id differs.
                        incoming.append(_obs(key, when, operation=f"op-{key}-twin", **params))
        out.append(incoming)
    return out


def _replay(
    runs: list[list[ExposureObservation]],
    runner: Runner,
    *,
    extra_for: Callable[[int, list[ExposureObservation]], dict[str, Any]] | None = None,
    **runner_kwargs: Any,
) -> list[tuple[Any, ...]]:
    persisted: list[dict[str, Any]] = []
    results = []
    for index, incoming in enumerate(runs):
        extra = extra_for(index, incoming) if extra_for else {}
        result = runner(
            list(persisted),
            projection_of(incoming, **extra.get("projection", {})),
            extra=extra.get("datasets"),
            **runner_kwargs,
        )
        assert result[0] == "ok", result
        results.append(result)
        persisted.extend(result[1])
    return results


def _by(rows: Any, key: str) -> dict[str, dict[str, Any]]:
    return {str(row[key]): row for row in rows}


def _column_diffs(left: dict[str, dict], right: dict[str, dict]) -> set[str]:
    assert left.keys() == right.keys()
    return {
        column
        for key in left
        for column in left[key]
        if left[key][column] != right[key].get(column)
    }


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("path", ["legacy", "slim"])
def test_dedupe_on_keeps_every_replay_column_except_count_and_last_observed(
    seed: int, path: str
) -> None:
    runs = _history_scenario(seed)
    runner = RUNNERS[path]
    baseline = _replay(runs, run_legacy, observation_dedupe=False)
    deduped = _replay(runs, runner)
    total_off = total_on = 0
    for before, after in zip(baseline, deduped, strict=True):
        total_off += len(before[1])
        total_on += len(after[1])
        current_off, current_on = _by(before[2], "current_key"), _by(after[2], "current_key")
        assert _column_diffs(current_off, current_on) <= EXPECTED_CURRENT_DIFF
        facts_off = _by(before[3]["gold_exposure_facts"], "fact_id")
        facts_on = _by(after[3]["gold_exposure_facts"], "fact_id")
        assert _column_diffs(facts_off, facts_on) <= EXPECTED_FACT_DIFF
        for table in ("gold_exposure_dimensions", "gold_exposure_facets", "gold_exposure_summaries"):
            identity = {"gold_exposure_dimensions": "dimension_key", "gold_exposure_facets": "facet_key", "gold_exposure_summaries": "summary_key"}[table]
            assert _column_diffs(_by(before[3][table], identity), _by(after[3][table], identity)) <= EXPECTED_FACT_DIFF
    # The scenario really contains unchanged re-observations.
    assert total_on < total_off


def test_scenarios_cover_flips_reintroduction_unknown_times_and_disappearance() -> None:
    seen: set[str] = set()
    for seed in range(6):
        for result in _replay(_history_scenario(seed), run_legacy, observation_dedupe=False):
            for row in result[2]:
                seen.add(f"state:{row['state']}")
                seen.add(f"quality:{row['first_detection_quality']}")
                seen.add(f"active:{row['active']}")
                if row["reintroduction_count"]:
                    seen.add("reintroduced")
                if len(json.loads(row["source_states_json"])) > 1:
                    seen.add("multi-family")
    assert {"reintroduced", "multi-family", "quality:unknown", "active:False", "active:True"} <= seen


@pytest.mark.parametrize("path", ["legacy", "slim"])
def test_dedupe_on_replay_is_identical_to_a_run_that_only_kept_the_kept_rows(path: str) -> None:
    """``observation_count``/``last_observed_at`` follow recorded changes only."""
    runs = _history_scenario(11)
    deduped = _replay(runs, RUNNERS[path])
    baseline = _replay(runs, run_legacy, observation_dedupe=False)
    final_on = _by(deduped[-1][2], "current_key")
    final_off = _by(baseline[-1][2], "current_key")
    assert all(final_on[key]["observation_count"] <= final_off[key]["observation_count"] for key in final_on)
    assert any(final_on[key]["observation_count"] < final_off[key]["observation_count"] for key in final_on)
    # Unchanged keys do not churn their current row once deduped.
    steady = [
        key for key in final_on
        if deduped[-2][2] and key in _by(deduped[-2][2], "current_key")
        and _by(deduped[-2][2], "current_key")[key]["change_version"] == final_on[key]["change_version"]
    ]
    assert steady


def test_dedupe_on_is_identical_on_the_legacy_and_slim_paths() -> None:
    runs = _history_scenario(3)
    legacy = _replay(runs, run_legacy)
    slim = _replay(runs, run_slim)
    for left, right in zip(legacy, slim, strict=True):
        assert left[1] == right[1]
        assert left[2] == right[2]
        assert left[3]["gold_exposure_facts"] == right[3]["gold_exposure_facts"]


def test_dedupe_on_is_a_noop_for_ids_and_for_rows_that_are_kept() -> None:
    """Golden ids: the kept rows are byte-identical to the rows ``off`` writes."""
    runs = _history_scenario(2)
    off = _replay(runs, run_legacy, observation_dedupe=False)
    on = _replay(runs, run_legacy)
    off_rows = {row["observation_id"]: row for result in off for row in result[1]}
    for result in on:
        for row in result[1]:
            assert row == off_rows[row["observation_id"]]


def test_aum_scopes_and_authoritative_absence_are_unchanged_by_dedupe() -> None:
    scope = ("tenant-a", "sub-a", "snapshot-1")
    from intelligence.vulnerability.exposure_projection import (
        AumLegacyRetirementCoverage,
    )

    def aum(key: int, day: float, run: int, severity: str = "Critical") -> ExposureObservation:
        return observation(
            key,
            family="azure_update_manager_missing",
            kind="kb",
            connection="snapshot-1",
            event_time=iso(day),
            ingested_at=iso(run),
            generation=f"g-{run}",
            operation=f"aum-{key}",
            payload={
                "severity": severity,
                "status": "missing",
                "kb_id": f"KB{key}",
                "last_modified": "2026-01-02T00:00:00Z",
                "payload_json": json.dumps({"lastObservedTimestamp": iso(day), "kbId": f"{key}"}),
            },
        )

    runs: list[list[ExposureObservation]] = []
    present = [set(range(8)), set(range(8)), {0, 1, 2, 3}, set(range(8)), {0, 5}]
    for run, keys in enumerate(present):
        runs.append([aum(key, 10 + run, 30 + run, "Low" if (run == 3 and key == 2) else "Critical") for key in sorted(keys)])

    def extra_for(index: int, incoming: list[ExposureObservation]) -> dict[str, Any]:
        return {
            "projection": {
                "aum_snapshot_scopes": frozenset({scope}),
                "authoritative_aum_scopes": frozenset({scope}),
                "authoritative_aum_current_keys": frozenset((*scope, item.current_key) for item in incoming),
                "aum_legacy_retirement_coverage": AumLegacyRetirementCoverage(
                    fully_authoritative_subscriptions=frozenset({("tenant-a", "sub-a")})
                ),
            },
            "datasets": {
                "metadata_patch_snapshot": [
                    {
                        "tenant_id": "tenant-a",
                        "subscription_id": "sub-a",
                        "connection_id": "snapshot-1",
                        "ingestion_run_id": GENERATION,
                        "status": "succeeded",
                        "completeness": "complete",
                        "freshness": "fresh",
                    }
                ],
                "silver_patch_snapshot_findings": [
                    {
                        "tenant_id": "tenant-a",
                        "subscription_id": "sub-a",
                        "connection_id": "snapshot-1",
                        "ingestion_run_id": GENERATION,
                        "target_resource_id": item.target_id,
                        "kb_id": json.loads(item.payload_json)["kb_id"],
                        "status": "missing",
                        "severity": "Critical",
                        "update_name": "u",
                        "resource_id": f"snap-{item.observation_id}",
                        "timestamp": iso(1),
                        "change_version": "1",
                    }
                    for item in incoming
                ],
            },
        }

    for path in ("legacy", "slim"):
        baseline = _replay(runs, run_legacy, extra_for=extra_for, observation_dedupe=False)
        deduped = _replay(runs, RUNNERS[path], extra_for=extra_for)
        dropped = 0
        for before, after in zip(baseline, deduped, strict=True):
            dropped += len(before[1]) - len(after[1])
            current_off, current_on = _by(before[2], "current_key"), _by(after[2], "current_key")
            assert _column_diffs(current_off, current_on) <= EXPECTED_CURRENT_DIFF
        assert dropped > 0


# --------------------------------------------------------------------------- #
# End to end through the sync service: progress/log, kill and resume
# --------------------------------------------------------------------------- #


def test_dedupe_reports_counts_in_log_and_stage_progress(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    lake = _Lake(tmp_path)
    events: list[dict[str, Any]] = []
    lake.sync(stage_progress_callback=events.append)
    completed = [
        event
        for event in events
        if event["stage"] == "temporal_observation_dedupe" and event["status"] == "completed"
    ]
    assert len(completed) == 1
    event = completed[0]
    assert event["dedupe_dropped"] + event["dedupe_kept"] == event["dedupe_incoming"] > 0
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("exposure_dedupe ")]
    assert len(lines) == 1
    assert lines[0].endswith(
        f" incoming={event['dedupe_incoming']} dropped={event['dedupe_dropped']} "
        f"kept={event['dedupe_kept']}"
    )


def test_a_killed_publication_resumes_to_the_same_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reference = _Lake(tmp_path / "reference")
    reference.sync()
    killed = _Lake(tmp_path / "killed")
    killed.crash_after_checkpoint(monkeypatch)
    resumed = killed.sync(replay_source_run_id="source-run-1")
    assert resumed.status == "completed"
    assert killed.generation() == reference.generation()
    for name in (*GOLD_TABLES, "gold_exposure_current", "silver_exposure_observations"):
        assert sorted(killed.table(name), key=lambda r: json.dumps(r, sort_keys=True, default=str)) == sorted(
            reference.table(name), key=lambda r: json.dumps(r, sort_keys=True, default=str)
        )
