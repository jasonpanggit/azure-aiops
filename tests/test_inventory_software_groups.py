"""The SQL-native software group reader must match the legacy projection exactly, without loading a snapshot."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from test_inventory_staged_reader import (  # noqa: F401  (fixtures)
    SCOPE,
    TOKEN,
    product,
    readers,
)

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.rbac import Authorizer, Grant, Principal
from api.runtime import _load_software_group_provider
from api.scope import Scope
from api.telemetry import ApiTelemetry
from intelligence.inventory.query_adapter import (
    InventoryQueryUnavailableError,
    InventorySqlReader,
)
from intelligence.inventory.software_groups import (
    SOFTWARE_GROUP_ENGINE,
    SoftwareReadMetadata,
    SqlSoftwareGroupReader,
)
from onboarding.service import SubscriptionOnboardingService

_PARITY_KEYS = (
    "groups", "facets", "represented_group_count", "summary", "source_status",
    "observed_at", "query_version", "generation_id", "requested_scope", "scope_qualification",
)


def _reader(readers):  # noqa: F811
    legacy = readers.legacy
    return SqlSoftwareGroupReader(
        reader=InventorySqlReader(readers.sql), generation=readers.product.generation,
        metadata=lambda: SoftwareReadMetadata(legacy.generation_id, legacy.observed_at, legacy.query_version),
        mappings=lambda: legacy.mapping_repository.read().mappings,
    )


def _assert_parity(readers, scope, **options):  # noqa: F811
    expected = readers.legacy.software_collection(scope, **options)
    result = _reader(readers).collection(scope, **options)
    for key in _PARITY_KEYS:
        assert result["data"][key] == expected["data"][key], key
    assert result["total"] == expected["total"]
    assert result["warnings"] == expected["warnings"]
    return result


@pytest.mark.parametrize("readers", ["software"], indirect=True)
@pytest.mark.parametrize("scope", [
    SCOPE,
    Scope.from_mapping({"subscription": ["sub-b"]}),
    Scope.from_mapping({"subscription": ["sub-a", "sub-b"]}),
    Scope.unrestricted(),
    Scope.from_mapping({"subscription": ["sub-a"], "environment": ["PROD"]}),
    Scope.from_mapping({"subscription": ["sub-a"], "environment": ["dev"]}),
    Scope.from_mapping({"subscription": ["sub-a"], "business_service": ["checkout"]}),
    Scope.from_mapping({"subscription": ["sub-a"], "subscription_connection": ["demo"]}),
    Scope.from_mapping({"subscription": ["unknown"]}),
])
@pytest.mark.parametrize("options", [
    {}, {"limit": 1}, {"offset": 1, "limit": 1}, {"query": "example"}, {"query": "nomatch"},
    {"filters": {"publisher": "Example"}}, {"filters": {"source_type": "arc"}},
    {"filters": {"source_type": "unlinked"}}, {"filters": {"software_name": "example app"}},
])
def test_software_groups_match_legacy_for_every_scope_and_page(readers, scope, options):  # noqa: F811
    _assert_parity(readers, scope, **options)


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_one_aggregate_query_with_parameterized_scope_and_no_row_transfer(readers):  # noqa: F811
    result = _reader(readers).collection(SCOPE)
    sql_calls = [call for call in readers.sql.calls if "software_observations" in call[0]]
    assert len(sql_calls) == 1
    sql, parameters, _ = sql_calls[0]
    assert "GROUP BY" in sql and "COUNT_BIG(*)" in sql
    assert "sub-a" in parameters and "sub-a" not in sql
    assert result["source_engine"] == SOFTWARE_GROUP_ENGINE
    assert result["product_generation_id"] == readers.product.generation
    assert result["source_table"].startswith("inventory_software_observations")


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_approved_mapping_merges_groups_exactly_like_legacy(readers):  # noqa: F811
    repository = readers.legacy.mapping_repository
    mapping = repository.suggest(
        raw_name="Example App", raw_version="v1.0", publisher="Example",
        canonical_name="Renamed App", canonical_version="2.0", method="operator",
        confidence=1.0, source_timestamp="2026-12-01T14:30:40+00:00",
    )
    repository.decide(
        mapping.mapping_id, decision="approved", expected_revision=mapping.revision,
        actor="test", scope_snapshot={},
    )
    result = _assert_parity(readers, SCOPE)
    assert [group["key"] for group in result["data"]["groups"]] == ["Renamed App|2.0"]
    assert result["data"]["groups"][0]["install_count"] == 2


@pytest.mark.parametrize("readers", ["software"], indirect=True)
@pytest.mark.parametrize("decision", ["suggested", "rejected"])
def test_nonapproved_mapping_excludes_rows_exactly_like_legacy(readers, decision):  # noqa: F811
    repository = readers.legacy.mapping_repository
    mapping = repository.suggest(
        raw_name="Example App", raw_version="v1.0", publisher="Example",
        canonical_name="Renamed App", canonical_version="2.0",
        source_timestamp="2026-12-01T14:30:40+00:00",
    )
    if decision == "rejected":
        repository.decide(
            mapping.mapping_id, decision="rejected", expected_revision=mapping.revision,
            actor="test", scope_snapshot={},
        )
    result = _assert_parity(readers, SCOPE)
    assert result["data"]["groups"] == [] and result["total"] == 0


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_sql_failure_is_unavailable_never_a_silent_empty_result(readers):  # noqa: F811
    readers.sql.failure = OSError("SQL unavailable")
    with pytest.raises(InventoryQueryUnavailableError):
        _reader(readers).collection(SCOPE)


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_unknown_filter_and_bad_page_are_rejected(readers):  # noqa: F811
    reader = _reader(readers)
    with pytest.raises(ValueError):
        reader.collection(SCOPE, filters={"os_name": "x"})
    with pytest.raises(ValueError):
        reader.collection(SCOPE, limit=0)


def _client(readers, *, reader=None, legacy=None):  # noqa: F811
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(readers.source_root / "onboarding"),
        authenticator=StaticTokenAuthenticator({
            TOKEN: Principal(subject="reader", grants=(Grant("reader", SCOPE),)),
        }),
        authorizer=Authorizer(), telemetry=ApiTelemetry(),
        inventory_provider=lambda: legacy,
        software_group_provider=(lambda: reader) if reader is not None else None,
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


_PATH = "/api/v1/inventory/software?subscription=sub-a"
_HEADERS = {"Authorization": f"Bearer {TOKEN}"}


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_route_is_sql_only_and_needs_no_legacy_provider(readers):  # noqa: F811
    client = _client(readers, reader=_reader(readers), legacy=None)
    response = client.get(f"{_PATH}&limit=5", headers=_HEADERS)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["pagination"]["total"] == 1
    assert payload["data"]["groups"][0]["install_count"] == 2
    assert payload["data"]["product_generation_id"] == readers.product.generation
    assert "SqlSoftwareGroupReader" in str(payload["evidence"])
    assert readers.sql.calls


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_route_fails_closed_with_a_sanitized_503(readers):  # noqa: F811
    readers.sql.failure = OSError("private SQL error")
    response = _client(readers, reader=_reader(readers), legacy=readers.legacy).get(_PATH, headers=_HEADERS)
    assert response.status_code == 503
    assert "private SQL error" not in response.text


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_route_denies_out_of_scope_requests_before_any_sql(readers):  # noqa: F811
    client = _client(readers, reader=_reader(readers))
    readers.sql.calls.clear()
    response = client.get("/api/v1/inventory/software?subscription=sub-b", headers=_HEADERS)
    assert response.status_code == 403
    assert not readers.sql.calls
    assert client.get(_PATH).status_code == 401


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_route_keeps_existing_behaviour_when_the_sql_reader_is_not_selected(readers):  # noqa: F811
    response = _client(readers, reader=None, legacy=readers.legacy).get(_PATH, headers=_HEADERS)
    assert response.status_code == 200, response.text
    assert "InventoryService" in str(response.json()["evidence"])
    assert not readers.sql.calls


def test_software_reader_provider_is_default_off(monkeypatch):
    monkeypatch.delenv("AIOPS_INVENTORY_SOFTWARE_READER", raising=False)
    assert _load_software_group_provider() is None
    monkeypatch.setenv("AIOPS_INVENTORY_SOFTWARE_READER", "sql")
    provider = _load_software_group_provider(runtime_provider=lambda: None)
    assert provider is not None
    with pytest.raises(InventoryQueryUnavailableError):
        provider()
