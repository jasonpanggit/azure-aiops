"""Inventory routes answer from the read port without requiring the in-memory service."""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from test_inventory_staged_reader import (
    TOKEN,
    SqliteInventoryReader,
    _staged,
    product,
    readers,
)

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.errors import ErrorCode
from api.rbac import Authorizer, Grant, Principal
from api.scope import Scope
from api.telemetry import ApiTelemetry
from intelligence.inventory.exports import InventoryExportStore
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.rollout import InventoryReaderStage, StagedInventoryReadPort
from intelligence.inventory.service import InventoryService
from onboarding.service import SubscriptionOnboardingService
from storage.onelake_documents import OneLakeDocumentStore

__all__ = ["SqliteInventoryReader", "product", "readers"]

HEADERS = {"Authorization": f"Bearer {TOKEN}"}
NO_SNAPSHOT = "The inventory provider has no loaded snapshot"


def _default_on(readers):
    return _staged(readers, InventoryReaderStage.DEFAULT_ON)


def _client(readers, port, *, legacy="present", export_store=None):
    def inventory_provider():
        if legacy == "raises":
            raise AssertionError("the in-memory inventory service must not be resolved")
        return readers.legacy if legacy == "present" else None

    context = ApiContext(
        onboarding=SubscriptionOnboardingService(readers.source_root / "onboarding"),
        authenticator=StaticTokenAuthenticator({
            TOKEN: Principal(subject="reader", grants=(
                Grant("reader", Scope.from_mapping({"subscription": ["sub-a"]})),
            )),
        }),
        authorizer=Authorizer(), telemetry=ApiTelemetry(),
        inventory_provider=inventory_provider,
        inventory_read_port_provider=lambda: port,
        inventory_export_store=export_store,
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


def _asset_params(readers):
    resource_id = readers.local.list_resources(Scope.from_mapping({"subscription": ["sub-a"]}))[
        "resources"
    ][0]["resource_id"]
    return {"subscription": "sub-a", "resource_id": resource_id}


@pytest.mark.parametrize("legacy", ["missing", "raises"])
def test_resources_and_asset_answer_from_sql_port_without_inmemory_service(readers, legacy):
    with_service = _client(readers, _default_on(readers))
    without_service = _client(readers, _default_on(readers), legacy=legacy)
    asset = _asset_params(readers)

    for path, params in (
        ("/api/v1/inventory/resources", {"subscription": "sub-a", "limit": 1}),
        ("/api/v1/inventory/asset", asset),
    ):
        expected = with_service.get(path, params=params, headers=HEADERS)
        actual = without_service.get(path, params=params, headers=HEADERS)
        assert expected.status_code == 200, expected.text
        assert actual.status_code == 200, actual.text
        assert actual.json() == expected.json()
        assert actual.json()["data"]["product_generation_id"] == readers.product.generation


@pytest.mark.parametrize("legacy", ["missing", "raises"])
def test_group_routes_answer_from_sql_port_without_inmemory_service(readers, legacy):
    client = _client(readers, _default_on(readers), legacy=legacy)
    for path in ("/api/v1/inventory/os", "/api/v1/inventory/paas"):
        response = client.get(path, params={"subscription": "sub-a"}, headers=HEADERS)
        assert response.status_code == 200, (path, response.text)


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_software_detail_answers_from_sql_port_without_inmemory_service(readers):
    client = _client(readers, _default_on(readers), legacy="raises")
    response = client.get(
        "/api/v1/inventory/software/Example App|1.0",
        params={"subscription": "sub-a"}, headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["product_generation_id"] == readers.product.generation


def test_not_found_scope_details_do_not_need_inmemory_service(readers):
    client = _client(readers, _default_on(readers), legacy="raises")
    response = client.get(
        "/api/v1/inventory/asset",
        params={"subscription": "sub-a", "resource_id": "/subscriptions/sub-a/missing"},
        headers=HEADERS,
    )
    assert response.status_code == 404
    assert response.json()["error"]["details"]["scope_qualification"] == "supported"


def test_generation_and_query_version_come_from_the_port_not_the_legacy_service(readers):
    stale = InventoryService(replace(
        readers.legacy.snapshot, generation_id="legacy-generation", query_version="legacy-v1",
        observed_at="2020-01-01T00:00:00+00:00",
    ))
    port = StagedInventoryReadPort(
        _default_on(readers).selector, InventoryReadPort(stale), readers.provider, lambda: None,
    )
    client = _client(readers, port)
    resources = client.get(
        "/api/v1/inventory/resources", params={"subscription": "sub-a"}, headers=HEADERS
    ).json()
    asset = client.get(
        "/api/v1/inventory/asset", params=_asset_params(readers), headers=HEADERS
    ).json()
    for payload in (resources, asset):
        assert payload["data"]["generation_id"] == "source-run"
        assert payload["data"]["query_version"] == "inventory-main-v1"
        assert payload["knowledge_version"] == "inventory-main-v1"
        assert "legacy-" not in str(payload)
        assert "2020-01-01" not in str(payload)


@pytest.mark.parametrize("method,path", [
    ("get", "/api/v1/inventory/narrative"),
    ("get", "/api/v1/inventory/software"),
    ("get", "/api/v1/inventory/software/mappings"),
    ("get", "/api/v1/inventory/os/Windows|2022/lifecycle"),
])
def test_routes_that_still_need_the_service_fail_as_before(readers, method, path):
    client = _client(readers, _default_on(readers), legacy="missing")
    response = getattr(client, method)(path, params={"subscription": "sub-a"}, headers=HEADERS)
    assert response.status_code == 503, response.text
    error = response.json()["error"]
    assert error["code"] == ErrorCode.PROVIDER_UNAVAILABLE
    assert error["message"] == NO_SNAPSHOT
    assert error["details"]["capability"] == "inventory"


def test_port_routes_keep_the_inventory_provider_error_when_nothing_is_loaded(readers):
    client = _client(readers, None, legacy="missing")
    for path in ("/api/v1/inventory/resources", "/api/v1/inventory/os", "/api/v1/inventory/asset"):
        params = {"subscription": "sub-a", "resource_id": "x"}
        response = client.get(path, params=params, headers=HEADERS)
        assert response.status_code == 503, response.text
        assert response.json()["error"]["message"] == NO_SNAPSHOT


@pytest.fixture
def export_store(tmp_path):
    return InventoryExportStore(OneLakeDocumentStore(tmp_path / "exports"))


def test_export_guard_uses_the_generation_pages_report_and_keeps_409(readers, export_store):
    stale = InventoryService(replace(readers.legacy.snapshot, generation_id="legacy-generation"))
    port = StagedInventoryReadPort(
        _default_on(readers).selector, InventoryReadPort(stale), readers.provider, lambda: None,
    )
    client = _client(readers, port, legacy="raises", export_store=export_store)
    for expected in ("legacy-generation", "other", "source-run-2"):
        response = client.post(
            "/api/v1/inventory/exports", json={"expected_generation_id": expected},
            headers=HEADERS,
        )
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == ErrorCode.CONFLICT
        assert response.json()["error"]["message"] == (
            "Inventory generation changed or is unreported; reload before capturing"
        )
    created = client.post(
        "/api/v1/inventory/exports", json={"expected_generation_id": "source-run"},
        headers=HEADERS,
    )
    assert created.status_code == 201, created.text
    manifest = created.json()["data"]["export"]
    assert manifest["generation_id"] == "source-run"
    assert manifest["query_version"] == "inventory-main-v1"
    assert manifest["total"] == readers.local.list_resources(
        Scope.from_mapping({"subscription": ["sub-a"]}), limit=None
    )["total"]


def test_export_scan_failure_is_a_sanitized_503_and_stores_nothing(readers, export_store):
    port = _default_on(readers)
    client = _client(readers, port, legacy="raises", export_store=export_store)
    readers.sql.failure = OSError("Server=tcp:secret-host.example")
    response = client.post(
        "/api/v1/inventory/exports", json={"expected_generation_id": "source-run"},
        headers=HEADERS,
    )
    assert response.status_code == 503, response.text
    assert "secret-host" not in response.text
    assert response.json()["error"]["message"] == "The selected inventory SQL export is unavailable"
    readers.sql.failure = None
    created = client.post(
        "/api/v1/inventory/exports", json={"expected_generation_id": "source-run"},
        headers=HEADERS,
    )
    assert created.status_code == 201, created.text


def test_export_without_stage_keeps_legacy_generation_guard(readers, export_store):
    local_port = InventoryReadPort(readers.legacy)
    client = _client(readers, local_port, export_store=export_store)
    mismatch = client.post(
        "/api/v1/inventory/exports", json={"expected_generation_id": "nope"}, headers=HEADERS
    )
    assert mismatch.status_code == 409
    created = client.post(
        "/api/v1/inventory/exports",
        json={"expected_generation_id": readers.legacy.generation_id}, headers=HEADERS,
    )
    assert created.status_code == 201, created.text


SECRET = "Password=hunter2;Server=tcp:secret-host.example;/subscriptions/sub-secret/rg/vm1"


class _UnavailablePort:
    def list_resources(self, scope, **options):
        from intelligence.inventory.query_adapter import InventoryQueryUnavailableError

        pyodbc_error = type("OperationalError", (Exception,), {"__module__": "pyodbc"})
        azure_error = type(
            "ServiceRequestError", (Exception,), {"__module__": "azure.core.exceptions"}
        )
        try:
            try:
                raise pyodbc_error("08S01", f"[08S01] connection reset {SECRET}")
            except Exception as inner:
                failure = azure_error(f"token {SECRET}")
                failure.error_code = "Throttled"
                failure.status_code = 429
                raise failure from inner
        except Exception as exc:
            raise InventoryQueryUnavailableError("Inventory SQL page is unavailable") from exc


def test_unavailable_page_logs_cause_classes_without_messages_or_identifiers(readers, caplog):
    from api.failure_log import FAILURES

    FAILURES._entries.clear()
    client = _client(readers, _UnavailablePort(), legacy="missing")
    with caplog.at_level("WARNING", logger="api.routers.inventory"):
        response = client.get(
            "/api/v1/inventory/resources", params={"subscription": "sub-a", "q": SECRET},
            headers=HEADERS,
        )
    assert response.status_code == 503
    assert response.json()["error"]["message"] == "The selected inventory SQL page is unavailable"
    lines = [r.getMessage() for r in caplog.records if r.name == "api.routers.inventory"]
    assert lines == [(
        "inventory_sql_unavailable route=list_resources error=InventoryQueryUnavailableError "
        "reason=inventory_sql_page_is_unavailable "
        "cause=azure.core.exceptions.ServiceRequestError>pyodbc.OperationalError "
        "error_code=Throttled status_code=429 sqlstate=08S01"
    )]
    assert all(r.exc_info is None for r in caplog.records)
    for secret in ("hunter2", "secret-host", "sub-secret", "connection reset", "token"):
        assert secret not in lines[0]
