"""Healthy Defender sub-assessments close their open exposure findings."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from fabric.dataset_mapper import (
    _defender_finding_row,
    _defender_resolution_row,
    temporal_products_from_legacy,
)
from fabric_pipelines.exposure_observation_dedupe import stable_content_digest
from onboarding.defender_normalize import (
    normalize_vulnerability_resolutions,
    normalize_vulnerability_subassessments,
)
from onboarding.graph_normalize import Normalizer
from tests.exposure_history_slim_support import GENERATION, run_legacy, run_slim

VM = (
    "/subscriptions/sub-1/resourceGroups/rg-1/providers/"
    "Microsoft.Compute/virtualMachines/vm-1"
)
OBSERVED = "2026-03-01T00:00:00Z"


def _row(status: str, assessed: str, cve: str = "CVE-2026-0001") -> dict[str, Any]:
    return {
        "id": "/subscriptions/sub-1/providers/Microsoft.Security/assessments/a-1/subAssessments/s-1",
        "name": "s-1",
        "subscriptionId": "sub-1",
        "tenantId": "tenant-1",
        "properties": {
            "status": {"code": status},
            "timeGenerated": assessed,
            "description": "desc",
            "remediation": "fix",
            "resourceDetails": {"Source": "Azure", "Id": VM},
            "additionalData": {"cveId": cve, "softwareName": "OpenSSL"},
        },
    }


def _projection(status: str, assessed: str, cve: str = "CVE-2026-0001"):
    row = _row(status, assessed, cve)
    findings = [
        _defender_finding_row(entity, "run")
        for entity in normalize_vulnerability_subassessments(row, OBSERVED)
    ]
    resolutions = [
        _defender_resolution_row(entity, "run")
        for entity in normalize_vulnerability_resolutions(row, OBSERVED)
    ]
    return temporal_products_from_legacy(
        {"silver_defender_findings": findings},
        generation_id=GENERATION,
        ingested_at=assessed,
        defender_resolutions=resolutions,
    )


def _run(path: str, persisted: list[dict[str, Any]], projection):
    runner = run_slim if path == "slim" else run_legacy
    outcome = runner(persisted, projection)
    assert outcome[0] == "ok", outcome
    return outcome[1], outcome[2]


def _history(path: str, *runs: tuple[str, str]):
    """Replay runs in order; return persisted rows and the last current rows."""
    persisted: list[dict[str, Any]] = []
    new_rows: tuple[dict[str, Any], ...] = ()
    current: tuple[dict[str, Any], ...] = ()
    for status, assessed in runs:
        new_rows, current = _run(path, persisted, _projection(status, assessed))
        persisted = [*persisted, *(dict(row) for row in new_rows)]
    return persisted, new_rows, current


@pytest.mark.parametrize("status", ["Healthy", "Resolved", "NotApplicable", "Not Applicable"])
def test_inactive_row_yields_resolution_with_the_actionable_id(status: str) -> None:
    unhealthy = normalize_vulnerability_subassessments(_row("Unhealthy", "t"), OBSERVED)
    assert normalize_vulnerability_subassessments(_row(status, "t"), OBSERVED) == []
    resolutions = normalize_vulnerability_resolutions(_row(status, "t"), OBSERVED)
    assert [(r["id"], r["cveId"], r["targetResourceId"]) for r in resolutions] == [
        (u["id"], u["cveId"], u["targetResourceId"]) for u in unhealthy
    ]
    assert resolutions[0]["status"] == status
    assert normalize_vulnerability_resolutions(_row("Unhealthy", "t"), OBSERVED) == []


def test_graph_keeps_actionable_entities_and_relationships_unchanged() -> None:
    def graph(rows):
        return Normalizer().normalize(
            {"defender_subassessments": rows}, datetime(2026, 9, 1, tzinfo=UTC)
        )

    base = graph([_row("Unhealthy", "t")])
    mixed = graph([_row("Unhealthy", "t"), _row("Healthy", "t", cve="CVE-2026-0002")])
    assert mixed.entities["DefenderVulnerabilityFinding"] == base.entities[
        "DefenderVulnerabilityFinding"
    ]
    assert mixed.relationships == base.relationships
    assert [e["cveId"] for e in mixed.entities["DefenderVulnerabilityResolution"]] == [
        "CVE-2026-0002"
    ]
    # A key some row still reports unhealthy is never closed.
    both = graph([_row("Unhealthy", "t"), _row("Healthy", "t")])
    assert both.entities["DefenderVulnerabilityResolution"] == []


def test_resolution_has_stable_digest_distinct_from_the_open_observation() -> None:
    open_obs = _projection("Unhealthy", "2026-03-01T00:00:00Z").observations[0]
    closed = _projection("Healthy", "2026-03-02T00:00:00Z").observations
    assert [o.event for o in closed] == ["resolved"]
    assert stable_content_digest(closed[0]) is not None
    assert stable_content_digest(closed[0]) != stable_content_digest(open_obs)
    assert closed[0].current_key == open_obs.current_key


@pytest.mark.parametrize("path", ["legacy", "slim"])
def test_healthy_closes_open_key_and_reintroduction_reopens_it(path: str) -> None:
    persisted, new_rows, current = _history(
        path,
        ("Unhealthy", "2026-03-01T00:00:00Z"),
        ("Healthy", "2026-03-02T00:00:00Z"),
    )
    assert [row["event"] for row in new_rows] == ["resolved"]
    assert [row["state"] for row in current] == ["resolved"]

    reopened = _run(path, persisted, _projection("Unhealthy", "2026-03-03T00:00:00Z"))
    assert [row["state"] for row in reopened[1]] == ["reintroduced"]
    assert [row["reintroduction_count"] for row in reopened[1]] == [1]


@pytest.mark.parametrize("path", ["legacy", "slim"])
def test_healthy_for_a_never_open_key_writes_nothing(path: str) -> None:
    new_rows, current = _run(path, [], _projection("Healthy", "2026-03-02T00:00:00Z"))
    assert new_rows == ()
    assert current == ()


@pytest.mark.parametrize("path", ["legacy", "slim"])
def test_repeating_the_resolution_adds_no_second_resolved_row(path: str) -> None:
    persisted, _, _ = _history(
        path,
        ("Unhealthy", "2026-03-01T00:00:00Z"),
        ("Healthy", "2026-03-02T00:00:00Z"),
    )
    again, current = _run(path, persisted, _projection("Healthy", "2026-03-02T00:00:00Z"))
    assert again == ()
    later, _ = _run(path, persisted, _projection("Healthy", "2026-03-04T00:00:00Z"))
    assert later == ()
    assert [row["state"] for row in current] == ["resolved"]
