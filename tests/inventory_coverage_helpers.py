"""Shared typed-source fixtures for inventory identity, bootstrap and refresh tests."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

from intelligence.vulnerability.acquisition import (
    AcquisitionFailure,
    AcquisitionFailureCode,
    AcquisitionSuccess,
    PagingProof,
    safe_error_summary,
)
from onboarding.config import ConnectorConfig
from onboarding.ingestion_service import IngestionService
from onboarding.inventory_coverage import validate_inventory_coverage
from ontology.subscription_connection import SubscriptionConnection

NOW = datetime(2026, 9, 7, 6, 30, tzinfo=UTC)
CONNECTION = SubscriptionConnection(
    connection_id="connection-a",
    name="connection-a",
    tenant_id="tenant-1",
    subscription_id="sub-1",
    is_active=True,
)
FIXTURE = Path(__file__).parent / "fixtures" / "mock_arg_responses.json"


class TypedSource:
    def __init__(self, clock, *, failure: str = "", missing: str = ""):
        self.clock = clock
        self.failure = failure
        self.missing = missing
        self.payload = json.loads(FIXTURE.read_text())

    def fetch(self, specs, subscriptions):
        result = {}
        for spec in specs:
            if spec.name == self.missing:
                continue
            now = self.clock()
            common = {
                "connection_id": CONNECTION.connection_id,
                "query_name": spec.name,
                "source_family": spec.source_family or spec.name,
                "scope": tuple(subscriptions),
                "attempted_at": now,
                "completed_at": now,
            }
            if spec.name == self.failure:
                code = AcquisitionFailureCode.PROVIDER_UNAVAILABLE
                result[spec.name] = AcquisitionFailure(
                    **common, error_code=code, error_summary=safe_error_summary(code)
                )
                continue
            rows = tuple(copy.deepcopy(self.payload.get(spec.name, [])))
            result[spec.name] = AcquisitionSuccess(
                **common,
                paging=PagingProof(1, 1000, 1000, len(rows), True, True),
                watermark=None,
                sequence=f"{spec.version}:1:{len(rows)}",
                rows=rows,
            )
        return result


def _service(root: Path, source: TypedSource, clock) -> IngestionService:
    return IngestionService(
        ConnectorConfig(
            output_dir=root,
            subscriptions=(CONNECTION.subscription_id,),
            tenant_id=CONNECTION.tenant_id,
            connection_context={"connection_id": CONNECTION.connection_id},
            cost_management_enabled=False,
        ),
        source=source,
        clock=clock,
    )


def _validate(manifest, datasets, *, now=NOW):
    return validate_inventory_coverage(
        manifest=manifest,
        source_datasets=datasets,
        connection_id=CONNECTION.connection_id,
        tenant_id=CONNECTION.tenant_id,
        subscription_id=CONNECTION.subscription_id,
        observed_at=NOW,
        now=now,
    )


