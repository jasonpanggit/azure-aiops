"""Connection tenant binding does not change acquisition health or evidence."""

import copy
from datetime import UTC, datetime

import pytest

from intelligence.vulnerability.acquisition import (
    AcquisitionFailure,
    AcquisitionFailureCode,
)
from onboarding.config import ConnectorConfig
from onboarding.ingestion_service import IngestionService, _bind_source_status_tenant


@pytest.mark.parametrize("completeness", ["unavailable", "stale", "healthy-empty", "complete"])
def test_status_binding_preserves_health_and_source_lineage(completeness):
    rows = [{
        "requested_scope": {"subscription": ["SUB-A"]},
        "completeness": completeness,
        "connection_id": "connection-a",
        "effective_generation": "last-known-good",
        "row_count": 0,
        "error_code": "provider_failed",
    }]
    before = copy.deepcopy(rows)
    result = _bind_source_status_tenant(rows, " Tenant-A ", ["sub-a"])
    assert rows == before
    assert result == [{**before[0], "tenant_id": "tenant-a"}]
    assert result[0] is not rows[0]


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ({"tenant_id": "tenant-b"}, "tenant conflicts"),
        ({"tenantId": "tenant-b"}, "tenant conflicts"),
        ({"tenant_id": "tenant-a", "tenantId": "tenant-b"}, "tenant conflicts"),
        ({"requested_scope": "sub-a"}, "scope is invalid"),
        ({"requested_scope": {"subscription": "sub-a"}}, "scope conflicts"),
        ({"requested_scope": {"subscription": ["sub-b"]}}, "scope conflicts"),
        ({"requested_scope": {"subscription": [""]}}, "scope conflicts"),
    ],
)
def test_status_binding_rejects_conflicts(row, message):
    with pytest.raises(ValueError, match=message):
        _bind_source_status_tenant([row], "tenant-a", ["sub-a"])


def test_status_binding_requires_configured_tenant():
    with pytest.raises(ValueError, match="tenant is required"):
        _bind_source_status_tenant([], "", ["sub-a"])


def test_failed_acquisition_publishes_tenant_without_inventory(tmp_path):
    now = datetime(2026, 11, 5, tzinfo=UTC)

    class FailedSource:
        def fetch(self, specs, subscriptions):
            return {
                spec.name: AcquisitionFailure(
                    connection_id="connection-a",
                    query_name=spec.name,
                    source_family=spec.source_family or spec.name,
                    scope=tuple(subscriptions),
                    attempted_at=now,
                    completed_at=now,
                    error_code=AcquisitionFailureCode.AUTHORIZATION_FAILED,
                    error_summary="Provider authorization failed.",
                )
                for spec in specs
                if spec.scope != "management_groups"
            }

    pipeline = IngestionService(
        ConnectorConfig(
            output_dir=tmp_path,
            tenant_id="tenant-a",
            subscriptions=("sub-a",),
            connection_context={"connection_id": "connection-a"},
        ),
        source=FailedSource(),
        clock=lambda: now,
    )
    manifest = pipeline.run()
    statuses = pipeline.store.read_dataset("situations/source_status")
    assert manifest["runId"]
    assert statuses
    assert all(row["tenant_id"] == "tenant-a" for row in statuses)
    acquisition_statuses = [row for row in statuses if "completeness" in row]
    assert acquisition_statuses
    assert all(row["completeness"] == "unavailable" for row in acquisition_statuses)
    assert pipeline.store.read_dataset("entities/Resource") == []
