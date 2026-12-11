"""Mapping evidence cites the published generation's observation time, as before the snapshot-free routes."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_inventory_mapping_service import _seeded
from test_inventory_staged_reader import SCOPE as STAGED_SCOPE
from test_inventory_staged_reader import (  # noqa: F401  (fixtures)
    _staged,
    product,
    readers,
)

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.evidence import classify_freshness
from api.rbac import Authorizer, Grant, Principal
from api.scope import Scope
from api.telemetry import ApiTelemetry
from intelligence.inventory import InventoryService
from intelligence.inventory.mapping_service import MappingReadService
from intelligence.inventory.query_adapter import InventoryQueryUnavailableError
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.rollout import (
    InventoryReaderSelector,
    InventoryReaderStage,
    StagedInventoryReadPort,
)
from onboarding.service import SubscriptionOnboardingService

TOKEN = "mapping-evidence-admin-token"
BASE = "/api/v1/inventory/software/mappings"
PARAMS = {"subscription": "sub-a"}
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
SNAPSHOT_OBSERVED_AT = "2026-12-01T14:30:40+00:00"


def _context(tmp_path, repository, *, snapshot: bool, port: Any = None, observed_at=SNAPSHOT_OBSERVED_AT):
    def inventory_provider():
        return InventoryService({"observed_at": observed_at}, mapping_repository=repository)

    return ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
        authenticator=StaticTokenAuthenticator({
            TOKEN: Principal(subject="op@example.com", grants=(Grant("admin"),)),
        }),
        authorizer=Authorizer(), telemetry=ApiTelemetry(),
        inventory_provider=inventory_provider if snapshot else (
            lambda: (_ for _ in ()).throw(AssertionError("snapshot must not be resolved"))
        ),
        inventory_read_port_provider=(lambda: port) if port is not None else None,
        software_mapping_provider=None if snapshot else (lambda: MappingReadService(repository)),
    )


def _client(context: ApiContext) -> TestClient:
    return TestClient(create_app(context), raise_server_exceptions=False)


def _evidence(response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    return response.json()["evidence"][0]


def _routes(client: TestClient, mapping_id: str, revision: int) -> list[dict[str, Any]]:
    """Evidence of list, detail and decide responses."""
    return [
        _evidence(client.get(BASE, params=PARAMS, headers=HEADERS)),
        _evidence(client.get(f"{BASE}/{mapping_id}", params=PARAMS, headers=HEADERS)),
        _evidence(client.post(
            f"{BASE}/approve", params=PARAMS, headers=HEADERS,
            json={"mapping_id": mapping_id, "expected_revision": revision, "reason": "ok"},
        )),
    ]


def _suggested(repository) -> tuple[str, int]:
    item = next(m for m in repository.read().mappings if m.status == "suggested" and m.raw_name == "Alpha")
    return item.mapping_id, item.revision


@pytest.mark.parametrize("observed_at", ["2020-01-01T00:00:00+00:00", "2099-01-01T00:00:00+00:00", ""])
def test_port_evidence_equals_the_snapshot_based_values(tmp_path, observed_at) -> None:
    old_repo, new_repo = _seeded(), _seeded()
    old = _client(_context(tmp_path, old_repo, snapshot=True, observed_at=observed_at))
    port = InventoryReadPort(
        InventoryService({"observed_at": observed_at}, mapping_repository=new_repo)
    )
    new = _client(_context(tmp_path, new_repo, snapshot=False, port=port))

    expected = _routes(old, *_suggested(old_repo))
    actual = _routes(new, *_suggested(new_repo))

    assert actual == expected
    assert all(item["timestamp"] == observed_at for item in actual)
    assert all(item["freshness"] == classify_freshness(observed_at) for item in actual)
    if observed_at.startswith("2020"):
        assert {item["freshness"] for item in actual} == {"stale"}


def test_without_a_read_port_evidence_falls_back_to_the_mapping_document(tmp_path) -> None:
    repository = _seeded()
    client = _client(_context(tmp_path, repository, snapshot=False))
    evidence = _evidence(client.get(BASE, params=PARAMS, headers=HEADERS))
    assert evidence["timestamp"] == repository.read().updated_at


def test_unresolvable_port_falls_back_instead_of_failing_the_route(tmp_path) -> None:
    repository = _seeded()

    class Unavailable:
        def evidence_observed_at(self, scope):
            raise InventoryQueryUnavailableError("Inventory product evidence is unavailable")

    client = _client(_context(tmp_path, repository, snapshot=False, port=Unavailable()))
    evidence = _evidence(client.get(BASE, params=PARAMS, headers=HEADERS))
    assert evidence["timestamp"] == repository.read().updated_at


def test_selected_scope_cites_the_published_generation_not_the_loaded_snapshot(readers, tmp_path) -> None:  # noqa: F811
    stale = InventoryService(replace(readers.legacy.snapshot, observed_at="2020-01-01T00:00:00+00:00"))
    selector = InventoryReaderSelector(InventoryReaderStage.DEFAULT_ON)
    port = StagedInventoryReadPort(selector, InventoryReadPort(stale), readers.provider, lambda: None)
    repository = _seeded()
    client = _client(_context(tmp_path, repository, snapshot=False, port=port))

    evidence = _evidence(client.get(BASE, params=PARAMS, headers=HEADERS))

    assert evidence["timestamp"] == readers.legacy.observed_at == SNAPSHOT_OBSERVED_AT
    assert evidence["freshness"] == classify_freshness(SNAPSHOT_OBSERVED_AT)
    assert port.evidence_observed_at(STAGED_SCOPE) == SNAPSHOT_OBSERVED_AT


def test_unselected_and_ineligible_scopes_cite_the_local_reader(readers) -> None:  # noqa: F811
    stale = InventoryReadPort(InventoryService(
        replace(readers.legacy.snapshot, observed_at="2020-01-01T00:00:00+00:00")
    ))
    canary = StagedInventoryReadPort(
        InventoryReaderSelector(InventoryReaderStage.CANARY, frozenset({"sub-a"})),
        stale, readers.provider, lambda: None,
    )
    assert canary.evidence_observed_at(STAGED_SCOPE) == SNAPSHOT_OBSERVED_AT
    assert canary.evidence_observed_at(Scope.from_mapping({"subscription": ["sub-b"]})) == (
        "2020-01-01T00:00:00+00:00"
    )
    default_on = _staged(readers, InventoryReaderStage.DEFAULT_ON)
    environment = Scope.from_mapping({"subscription": ["sub-a"], "environment": ["prod"]})
    assert default_on.evidence_observed_at(environment) == readers.legacy.observed_at


def test_unavailable_product_cites_the_local_reader(readers) -> None:  # noqa: F811
    def broken():
        raise InventoryQueryUnavailableError("No active inventory product")

    port = StagedInventoryReadPort(
        InventoryReaderSelector(InventoryReaderStage.DEFAULT_ON), readers.local, broken, lambda: None
    )
    assert port.evidence_observed_at(STAGED_SCOPE) == readers.legacy.observed_at
