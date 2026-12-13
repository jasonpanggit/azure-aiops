"""Narrative aggregates derive from SQL group queries and equal the in-memory projection."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from inventory_query_scenario import (
    SqliteInventorySqlReader,
    inventory_query_rows,
    inventory_service_payload,
)
from test_inventory_sql_os_lifecycle import SUB_A, SUB_B, SpyReader, _review_service

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.errors import ErrorCode
from api.rbac import Authorizer, Grant, Principal
from api.scope import Scope
from api.telemetry import ApiTelemetry
from intelligence.inventory.fabric_contracts import (
    generation_qualified_inventory_contracts,
)
from intelligence.inventory.mapping_repository import SoftwareMappingRepository
from intelligence.inventory.product_reader import InventorySqlReadPort
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
)
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService
from intelligence.inventory.sql_routing import SqlRoutedInventoryReadPort
from onboarding.service import SubscriptionOnboardingService

BOTH = Scope.from_mapping({"subscription": ["sub-a", "sub-b"]})
NOBODY = Scope.from_mapping({"subscription": ["sub-missing"]})
ALL = Scope.unrestricted()
OBSERVED_AT = "2026-12-01T00:00:00Z"
TOKEN = "narrative-admin-token"
PATH = "/api/v1/inventory/narrative"
_OS_BASE, _PAAS_BASE = inventory_query_rows()[0], inventory_query_rows()[1]


def _os(index: int, subscription: str, name: str | None, version: str | None, *,
        source: str = "azure_vm", review: bool = False) -> dict[str, Any]:
    return {
        **_OS_BASE, "family": "os", "subscription_id": subscription,
        "tenant_id": f"tenant-{subscription}", "resource_group": "rg-1",
        "resource_name": f"vm-{index:03d}", "os_name": name, "os_version": version,
        "os_source_type": source, "review_required": review,
        "resource_id": (
            f"/subscriptions/{subscription}/resourceGroups/rg-1"
            f"/providers/microsoft.compute/virtualmachines/vm-{index:03d}"
        ),
    }


def _paas(index: int, subscription: str) -> dict[str, Any]:
    return {
        **_PAAS_BASE, "family": "paas", "subscription_id": subscription,
        "tenant_id": f"tenant-{subscription}", "resource_group": "rg-1",
        "resource_name": f"site-{index:03d}",
        "resource_id": (
            f"/subscriptions/{subscription}/resourceGroups/rg-1"
            f"/providers/microsoft.web/sites/site-{index:03d}"
        ),
    }


def _software(index: int, subscription: str, name: str, version: str, *,
              publisher: str = "Acme", source: str = "arc", join: str = "linked") -> dict[str, Any]:
    return {
        "software_name": name, "software_version": version,
        "canonical_name": name, "canonical_version": version,
        "canonical_identity": f"{name}|{version}",
        "raw_software_name": name, "raw_software_version": f"raw-{version}",
        "resource_id": f"/subscriptions/{subscription}/machines/m-{index:03d}",
        "machine_name": f"m-{index:03d}", "computer": f"m-{index:03d}",
        "source_computer_id": f"m-{index:03d}", "source_type": source,
        "join_status": join, "resource_join_status": join,
        "subscription_id": subscription, "resource_group": "rg-1", "environment": "prod",
        "publisher": publisher, "software_type": "Application",
        "observed_at": OBSERVED_AT, "time_generated": OBSERVED_AT,
        "evidence": [{
            "source_engine": "Azure Monitor Logs", "source_table": "ConfigurationData",
            "observed_at": OBSERVED_AT, "source_id": f"m-{index:03d}", "query_version": "v1",
        }],
    }


def _sample() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    os_specs = [
        ("sub-a", "Debian", "11"), ("sub-a", "Debian", "11"), ("sub-a", "Debian", "11"),
        ("sub-a", "Debian", "12"), ("sub-a", "Debian", "12"),
        ("sub-a", "Debian", "99"),
        ("sub-a", "Contoso OS", "1"),
        ("sub-a", "debian", "11"), ("sub-a", "debian", "11"), ("sub-a", "debian", "11"),
        ("sub-a", "", ""),
        ("sub-b", "Debian", "11"), ("sub-b", "Debian", "11"),
        ("sub-b", "Only B", "1"),
    ]
    os_rows = [_os(i, *spec) for i, spec in enumerate(os_specs)]
    os_rows[3]["os_source_type"] = "arc"
    os_rows[4] = _os(4, "sub-a", "Debian", "12", source="arc", review=True)
    # More than twelve groups in sub-a so the top-N truncation and ties are exercised.
    os_rows += [_os(100 + i, "sub-a", f"Filler {i:02d}", "1") for i in range(14)]
    os_rows += [_paas(500 + i, "sub-a") for i in range(3)] + [_paas(600, "sub-b")]
    software_specs = [
        ("sub-a", "Example App", "1.0"), ("sub-a", "Example App", "1.0"),
        ("sub-a", "Example App", "1.0"), ("sub-b", "Example App", "1.0"),
        ("sub-a", "Tie One", "2.0"), ("sub-a", "Tie One", "2.0"),
        ("sub-a", "Tie Two", "2.0"), ("sub-a", "Tie Two", "2.0"),
        ("sub-b", "Only B App", "9.0"),
    ]
    software = [_software(i, *spec) for i, spec in enumerate(software_specs)]
    software[1] = _software(1, "sub-a", "Example App", "1.0", join="unlinked", source="azure_vm")
    software += [_software(100 + i, "sub-a", f"Filler App {i:02d}", "1.0") for i in range(14)]
    return os_rows, software


def _payload(os_rows: list[dict[str, Any]], software: list[dict[str, Any]]) -> dict[str, Any]:
    payload = {
        **inventory_service_payload(os_rows),
        "observed_at": OBSERVED_AT, "generation_id": "source-1", "query_version": "v1",
        "software_observations": software,
        "software_source_status": {"logs": {
            "state": "ready", "observed_at": OBSERVED_AT, "query_version": "v1",
            "workspace_count": 1,
        }},
    }
    payload["observations"] = [
        {
            **observation, "source_type": row.get("os_source_type", "azure_vm"),
            "review_required": row.get("review_required", False),
            "evidence": [{
                "source_engine": "Azure Resource Graph", "source_table": "Resources",
                "observed_at": OBSERVED_AT, "source_id": row["resource_id"],
            }],
        }
        for observation, row in zip(
            payload["observations"], (r for r in os_rows if r["family"] == "os"), strict=True
        )
    ]
    return payload


def _load_software(sql: SqliteInventorySqlReader, generation: str, rows: list[dict[str, Any]]) -> None:
    contracts = generation_qualified_inventory_contracts()
    for logical in ("inventory/software_observations", "inventory/software_source_status"):
        contract = contracts[logical]
        columns = ", ".join(f'"{field.name}"' for field in contract.schema)
        if (
            sql.connection.execute(
                "SELECT 1 FROM dbo.sqlite_master WHERE name = ?", (contract.table_name,)
            ).fetchone() is None
        ):
            sql.connection.execute(f'CREATE TABLE dbo."{contract.table_name}" ({columns})')
    table = contracts["inventory/software_observations"]
    scalar = [
        field.name for field in table.schema
        if field.name not in {"raw_identity", "evidence", "mapping_provenance"}
    ]
    for row in rows:
        values = {
            **row, "product_generation_id": generation,
            "subscription_scope_key": row["subscription_id"],
            "mapping_revision": 0, "mapping_confidence": 0.0,
        }
        sql.connection.execute(
            f'INSERT INTO dbo."{table.table_name}" ({", ".join(chr(34) + n + chr(34) for n in scalar)}) '
            f'VALUES ({", ".join("?" for _ in scalar)})',
            [values.get(name, "") for name in scalar],
        )
    status = contracts["inventory/software_source_status"]
    sql.connection.execute(
        f'INSERT INTO dbo."{status.table_name}" ("product_generation_id", "source_type", "state", '
        '"observed_at", "query_version", "row_count", "error", "workspace_count", "requested_scope") '
        "VALUES (?, 'logs', 'ready', ?, 'v1', ?, '', 1, '')",
        (generation, OBSERVED_AT, len(rows)),
    )


def _env(tmp_path: Path, os_rows=None, software=None) -> SimpleNamespace:
    """A SQL-routed port whose legacy snapshot is empty, beside an in-memory baseline."""
    if os_rows is None and software is None:
        os_rows, software = _sample()
    os_rows, software = os_rows or [], software or []
    review = _review_service(tmp_path / "eol.json")
    mappings = SoftwareMappingRepository()
    source = InventoryService(
        _payload(os_rows, software), eol_review=review, mapping_repository=mappings
    )
    sql = SqliteInventorySqlReader({"gen-1": os_rows, "gen-2": []})
    _load_software(sql, "gen-1", software)
    spy = SpyReader(sql)
    adapter = FabricSqlInventoryQueryAdapter(
        reader=spy, generation="gen-1", sql_generation_visibility_verifier=lambda _g: True
    )
    product = InventorySqlReadPort(adapter=adapter, source=InventoryReadPort(source))
    empty = InventoryReadPort(InventoryService({"observations": []}, eol_review=review))
    staged = SqlRoutedInventoryReadPort(lambda: product, review)
    return SimpleNamespace(
        source=source, baseline=InventoryReadPort(source), sql=sql, spy=spy, staged=staged,
        empty=empty, mappings=mappings, tmp_path=tmp_path, review=review,
    )


def _client(env: SimpleNamespace, port: Any) -> TestClient:
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(env.tmp_path / "onboarding"),
        authenticator=StaticTokenAuthenticator({
            TOKEN: Principal(subject="admin", grants=(Grant("admin"),)),
        }),
        authorizer=Authorizer(), telemetry=ApiTelemetry(),
        inventory_provider=lambda: (_ for _ in ()).throw(
            AssertionError("the in-memory inventory service must not be resolved")
        ),
        inventory_read_port_provider=lambda: port,
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


def _call(client: TestClient, params: dict[str, str]):
    return client.get(PATH, params=params, headers={"Authorization": f"Bearer {TOKEN}"})


def _body(response) -> dict[str, Any]:
    body = response.json()
    return {key: body[key] for key in ("data", "evidence", "scope", "knowledge_version", "warnings")}


@pytest.mark.parametrize("scope", [ALL, SUB_A, SUB_B, BOTH, NOBODY])
def test_sql_narrative_aggregates_equal_in_memory_for_every_scope(tmp_path, scope) -> None:
    env = _env(tmp_path)
    actual = env.staged.narrative(scope)
    expected = env.baseline.narrative(scope)
    assert actual.aggregates == expected.aggregates
    assert (actual.observed_at, actual.query_version) == (OBSERVED_AT, "v1")
    assert (actual.observed_at, actual.query_version) == (expected.observed_at, expected.query_version)


def test_aggregates_are_truncated_ordered_and_tie_broken_like_in_memory(tmp_path) -> None:
    env = _env(tmp_path)
    aggregates = env.staged.narrative(SUB_A).aggregates
    assert aggregates["os_group_count"] > 12 and len(aggregates["os_groups"]) == 12
    assert aggregates["software_group_count"] > 12 and len(aggregates["software_groups"]) == 12
    keys = [group["key"] for group in aggregates["os_groups"]]
    # Equal counts fall back to the casefolded key, then the exact key.
    assert keys[:2] == ["Debian|11", "debian|11"]
    software = [group["key"] for group in aggregates["software_groups"]]
    assert software[:3] == ["Example App|1.0", "Tie One|2.0", "Tie Two|2.0"]
    assert aggregates["lifecycle_counts"] == env.baseline.narrative(SUB_A).aggregates["lifecycle_counts"]
    assert aggregates["lifecycle_counts"].get("review", 0) >= 1  # flagged row and unknown OS
    assert aggregates["paas_resource_count"] == 3


def test_selected_narrative_is_sql_derived_in_four_bounded_queries(tmp_path) -> None:
    env = _env(tmp_path)
    env.staged.narrative(SUB_A)
    operations = [call.sql for call in env.spy.calls]
    assert len(operations) == 4
    assert all(call.max_rows is not None and call.max_rows <= 50_000 for call in env.spy.calls)
    assert all("sub-a" not in call.sql and "sub-b" not in call.parameters for call in env.spy.calls)
    scoped = [call for call in env.spy.calls if "source_status" not in call.sql]
    assert len(scoped) == 3 and all("sub-a" in call.parameters for call in scoped)
    assert sum("GROUP BY" in sql for sql in operations) == 3
    assert not any("SELECT TOP" in sql or "OFFSET" in sql for sql in operations)


def test_scope_never_widens_to_another_subscription(tmp_path) -> None:
    env = _env(tmp_path)
    text = str(env.staged.narrative(SUB_A).aggregates)
    assert "Only B" not in text and "sub-b" not in text
    nobody = env.staged.narrative(NOBODY).aggregates
    assert nobody["os_machine_count"] == 0 and nobody["software_install_count"] == 0
    assert nobody["os_groups"] == [] and nobody["software_groups"] == []
    assert nobody == env.baseline.narrative(NOBODY).aggregates


def test_empty_estate_matches_in_memory(tmp_path) -> None:
    env = _env(tmp_path, [], [])
    for scope in (ALL, SUB_A):
        actual = env.staged.narrative(scope)
        assert actual.aggregates == env.baseline.narrative(scope).aggregates
        assert actual.aggregates["os_machine_count"] == 0


@pytest.mark.parametrize("decision", ["approved", "suggested", "rejected"])
def test_software_mappings_apply_exactly_like_in_memory(tmp_path, decision) -> None:
    env = _env(tmp_path)
    mapping = env.mappings.suggest(
        raw_name="Tie One", raw_version="raw-2.0", publisher="Acme",
        canonical_name="Example App", canonical_version="1.0",
        source_timestamp="2026-12-01T00:00:00+00:00",
    )
    if decision != "suggested":
        env.mappings.decide(
            mapping.mapping_id, decision=decision, expected_revision=mapping.revision,
            actor="test", scope_snapshot={},
        )
    for scope in (SUB_A, ALL):
        assert env.staged.narrative(scope).aggregates == env.baseline.narrative(scope).aggregates


@pytest.mark.parametrize("scope", [
    Scope.from_mapping({"subscription": ["sub-a"], "environment": ["pr\u00f6d"]}),
    Scope.from_mapping({"environment": ["pr\u00f6d", "prod"]}),
])
def test_non_ascii_environment_scopes_are_served_from_sql_exactly_like_the_baseline(
    tmp_path, scope
) -> None:
    env = _env(tmp_path)
    assert env.staged.narrative(scope).aggregates == env.baseline.narrative(scope).aggregates
    assert env.spy.calls


@pytest.mark.parametrize("scope", [
    Scope.from_mapping({"subscription": ["sub-a"], "environment": ["prod"]}),
    Scope.from_mapping({"environment": ["Production", "prod"]}),
    Scope.from_mapping({"subscription": ["sub-a"], "business_service": ["checkout"]}),
    Scope.from_mapping({"subscription_connection": ["demo"]}),
])
def test_dimension_scopes_are_served_from_sql_exactly_like_the_baseline(tmp_path, scope) -> None:
    env = _env(tmp_path)
    assert env.staged.narrative(scope).aggregates == env.baseline.narrative(scope).aggregates
    if set(scope.dimensions) & {"business_service", "subscription_connection"}:
        # No row attributes these dimensions: empty aggregates without reading observations.
        assert env.baseline.narrative(scope).aggregates["os_machine_count"] == 0
        assert not [call for call in env.spy.calls if "_observations" in call.sql]
    else:
        assert env.spy.calls


def test_every_subscription_is_served_from_sql_without_a_canary_list(tmp_path) -> None:
    env = _env(tmp_path)
    assert env.staged.narrative(SUB_A).aggregates == env.baseline.narrative(SUB_A).aggregates
    queries = len(env.spy.calls)
    assert queries == 4
    assert env.staged.narrative(SUB_B).aggregates == env.baseline.narrative(SUB_B).aggregates
    assert len(env.spy.calls) > queries


@pytest.mark.parametrize("name", ["Débian", "Debian ", " Debian", "Debian™", "Stra\u00dfe", "Debian\u200b"])
def test_non_ascii_or_padded_os_identity_equals_the_in_memory_narrative(tmp_path, name) -> None:
    os_rows, software = _sample()
    os_rows.append(_os(900, "sub-a", name, "1"))
    env = _env(tmp_path, os_rows, software)
    for scope in (SUB_A, SUB_B):
        assert env.staged.narrative(scope).aggregates == env.baseline.narrative(scope).aggregates


@pytest.mark.parametrize("name", ["Café", "Visual Studio™", "Ünïcode ®", "Stra\u00dfe", "\u0130stanbul"])
def test_non_ascii_software_identity_equals_the_in_memory_narrative(tmp_path, name) -> None:
    os_rows, software = _sample()
    software.append(_software(900, "sub-a", name, "1.0"))
    software.append(_software(901, "sub-a", name.casefold(), "1.0"))
    env = _env(tmp_path, os_rows, software)
    assert env.staged.narrative(SUB_A).aggregates == env.baseline.narrative(SUB_A).aggregates


@pytest.mark.parametrize("table,statement", [
    ("os", "DELETE FROM dbo.{table} WHERE resource_id LIKE '%vm-000'"),
    ("os", "UPDATE dbo.{table} SET os_version = '12' WHERE resource_id LIKE '%vm-000'"),
    ("os", "UPDATE dbo.{table} SET review_required = 1 WHERE resource_id LIKE '%vm-001'"),
    ("software", "DELETE FROM dbo.{table} WHERE machine_name = 'm-000'"),
    ("resource", "DELETE FROM dbo.{table} WHERE resource_id LIKE '%site-500'"),
])
def test_any_sql_difference_from_the_source_projection_is_unavailable(
    tmp_path, table, statement
) -> None:
    env = _env(tmp_path)
    contracts = generation_qualified_inventory_contracts()
    name = contracts[f"inventory/{table}_observations"].table_name
    env.sql.connection.execute(statement.format(table=f'"{name}"'))
    with pytest.raises(InventoryQueryUnavailableError, match="differs"):
        env.staged.narrative(SUB_A)


def test_sql_transport_failure_is_unavailable(tmp_path, monkeypatch) -> None:
    env = _env(tmp_path)

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("SQL unavailable")

    monkeypatch.setattr(env.spy, "query", broken)
    with pytest.raises(InventoryQueryUnavailableError):
        env.staged.narrative(SUB_A)


def test_route_response_equals_in_memory_and_never_resolves_the_service(tmp_path) -> None:
    env = _env(tmp_path)
    sql_client = _client(env, env.staged)
    memory_client = _client(env, env.baseline)
    for params in ({}, {"subscription": "sub-a"}, {"subscription": "sub-b"}, {"subscription": "sub-missing"}):
        actual, expected = _call(sql_client, params), _call(memory_client, params)
        assert actual.status_code == expected.status_code == 200, actual.text
        assert _body(actual) == _body(expected)
    body = _call(sql_client, {"subscription": "sub-a"}).json()
    assert body["evidence"][0]["timestamp"] == OBSERVED_AT
    assert body["knowledge_version"] == "v1"
    assert body["data"]["citations"]


def test_route_mismatch_is_a_sanitized_503(tmp_path) -> None:
    env = _env(tmp_path)
    name = generation_qualified_inventory_contracts()["inventory/os_observations"].table_name
    env.sql.connection.execute(f'DELETE FROM dbo."{name}" WHERE resource_id LIKE \'%vm-000\'')
    response = _call(_client(env, env.staged), {"subscription": "sub-a"})
    assert response.status_code == 503, response.text
    error = response.json()["error"]
    assert error["code"] == ErrorCode.PROVIDER_UNAVAILABLE
    assert error["message"] == "The selected inventory SQL narrative is unavailable"
    assert error["details"]["capability"] == "inventory"
    assert error["details"]["provider_state"] == "unavailable"
    assert "differs" not in response.text and "vm-000" not in response.text
