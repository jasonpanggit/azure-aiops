"""Software mapping routes answer from the mapping repository, not the inventory snapshot."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_inventory_mapping_service import _seeded

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.rbac import Authorizer, Grant, Principal
from api.scope import Scope
from api.telemetry import ApiTelemetry
from intelligence.inventory import InventoryService
from intelligence.inventory.mapping_service import MappingReadService
from onboarding.service import SubscriptionOnboardingService

OPERATOR = "mapping-operator-0123456789"
READER = "mapping-reader-0123456789"
BASE = "/api/v1/inventory/software/mappings"


def _client(tmp_path, repository, *, legacy: str) -> TestClient:
    def inventory_provider():
        if legacy == "raises":
            raise AssertionError("the in-memory inventory service must not be resolved")
        return InventoryService(
            {"observed_at": "2026-08-26T00:00:00Z"}, mapping_repository=repository
        )

    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
        authenticator=StaticTokenAuthenticator({
            OPERATOR: Principal(subject="op@example.com", grants=(Grant("admin"),)),
            READER: Principal(subject="reader@example.com", grants=(
                Grant("reader", Scope.from_mapping({"subscription": ["sub-a"]})),
            )),
        }),
        authorizer=Authorizer(), telemetry=ApiTelemetry(),
        inventory_provider=inventory_provider,
        software_mapping_provider=(
            (lambda: MappingReadService(repository)) if legacy == "raises" else None
        ),
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


def _headers(token: str = OPERATOR) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _stable(response) -> tuple[int, Any]:
    """Status and body without request ids and mutation timestamps."""
    body = response.json()
    if isinstance(body, dict):
        body = {key: value for key, value in body.items() if key not in {"request_id", "meta"}}
    return response.status_code, _strip_times(body)


def _strip_times(value: Any) -> Any:
    times = {"decided_at", "updated_at", "created_at", "timestamp", "request_id", "correlation_id"}
    if isinstance(value, dict):
        return {k: "<time>" if k in times else _strip_times(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_times(item) for item in value]
    return value


def _pair(tmp_path):
    # Same seed, independent repositories: the old path mutates one, the new path the other.
    return (
        _client(tmp_path, _seeded(), legacy="present"),
        _client(tmp_path, _seeded(), legacy="raises"),
    )


def _without_evidence_timestamp(status_body: tuple[int, Any]) -> tuple[int, Any]:
    status, body = status_body
    if isinstance(body, dict):
        body = {
            **body,
            "evidence": [
                {k: v for k, v in item.items() if k not in {"timestamp", "freshness"}}
                for item in body.get("evidence", [])
            ],
        }
    return status, body


@pytest.mark.parametrize("params", [
    {"subscription": "sub-a"},
    {"subscription": "sub-b"},
    {"subscription": "sub-z"},
    {"subscription": "sub-a", "limit": 2},
    {"subscription": "sub-a", "limit": 2, "offset": 2},
    {"subscription": "sub-a", "limit": 2, "offset": 99},
])
def test_list_and_detail_match_inmemory_path_without_the_snapshot(tmp_path, params) -> None:
    old, new = _pair(tmp_path)

    listed_old = old.get(BASE, params=params, headers=_headers())
    listed_new = new.get(BASE, params=params, headers=_headers())
    assert listed_new.status_code == 200
    assert _without_evidence_timestamp(_stable(listed_new)) == _without_evidence_timestamp(
        _stable(listed_old)
    )

    for item in listed_old.json()["data"]["mappings"]:
        path = f"{BASE}/{item['mapping_id']}"
        assert _without_evidence_timestamp(
            _stable(new.get(path, params=params, headers=_headers()))
        ) == _without_evidence_timestamp(
            _stable(old.get(path, params=params, headers=_headers()))
        )

    missing_old = old.get(f"{BASE}/no-such-mapping", params=params, headers=_headers())
    missing_new = new.get(f"{BASE}/no-such-mapping", params=params, headers=_headers())
    assert missing_new.status_code == 404
    assert _stable(missing_new) == _stable(missing_old)


def test_decisions_match_inmemory_path_without_the_snapshot(tmp_path) -> None:
    old, new = _pair(tmp_path)
    params = {"subscription": "sub-a"}
    listed = old.get(BASE, params=params, headers=_headers()).json()["data"]["mappings"]
    suggested = next(m for m in listed if m["status"] == "suggested" and m["raw_name"] == "Alpha")
    approved = next(m for m in listed if m["status"] == "approved")
    outside = next(
        m for m in old.get(BASE, params={"subscription": "sub-b"}, headers=_headers())
        .json()["data"]["mappings"] if m["raw_name"] == "gamma"
    )

    def decide(client, action, mapping, revision, *, token=OPERATOR, path=False, scope=params):
        if path:
            return client.post(
                f"{BASE}/{mapping['mapping_id']}/{action}", params=scope, headers=_headers(token),
                json={"expected_revision": revision, "reason": "ok"},
            )
        return client.post(
            f"{BASE}/{action}", params=scope, headers=_headers(token),
            json={"mapping_id": mapping["mapping_id"], "expected_revision": revision,
                  "reason": "ok"},
        )

    steps = [
        ("approve", suggested, 7, {}),                       # stale revision -> 409
        ("approve", suggested, 0, {}),                       # decision
        ("reject", suggested, 1, {}),                        # repeat decision -> 409
        ("approve", suggested, 0, {"path": True}),           # stale on by-path form
        ("reject", approved, 1, {"path": True}),             # already decided -> 409
        ("approve", outside, 1, {}),                         # outside scope -> 404
        ("approve", {"mapping_id": "unknown"}, 0, {}),       # unknown -> 404
        ("reject", suggested, 1, {"token": READER, "scope": {"subscription": "sub-b"}}),  # 403
    ]
    statuses = []
    for action, mapping, revision, options in steps:
        response_old = decide(old, action, mapping, revision, **options)
        response_new = decide(new, action, mapping, revision, **options)
        assert _without_evidence_timestamp(_stable(response_new)) == _without_evidence_timestamp(
            _stable(response_old)
        )
        statuses.append(response_new.status_code)

    assert statuses == [409, 200, 409, 409, 409, 404, 404, 403]


def test_mapping_routes_do_not_resolve_the_inmemory_provider(tmp_path) -> None:
    client = _client(tmp_path, _seeded(), legacy="raises")

    response = client.get(BASE, params={"subscription": "sub-a"}, headers=_headers())

    assert response.status_code == 200
    evidence = response.json()["evidence"][0]
    assert evidence["source_table"] == "inventory/software_observations"
    assert evidence["timestamp"]  # the mapping document's last change


def test_empty_mapping_repository_lists_empty_without_the_snapshot(tmp_path) -> None:
    from intelligence.inventory.mapping_repository import SoftwareMappingRepository

    client = _client(tmp_path, SoftwareMappingRepository(), legacy="raises")

    response = client.get(BASE, params={"subscription": "sub-a"}, headers=_headers())

    assert response.status_code == 200
    body = response.json()
    assert body["data"]["mappings"] == []
    assert body["data"]["repository_revision"] == 0
    assert body["pagination"]["total"] == 0


def test_runtime_mapping_provider_reads_the_shared_document_without_inventory(
    tmp_path, monkeypatch
) -> None:
    import api.runtime as runtime_module

    monkeypatch.setattr(runtime_module, "aiops_home", lambda: tmp_path)
    provider = runtime_module._software_mapping_provider()

    service = provider()

    assert provider() is service
    assert service.mapping_collection(Scope.from_mapping({"subscription": ["sub-a"]}))[
        "total"
    ] == 0
