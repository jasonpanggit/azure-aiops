"""OS lifecycle review and confirmation resolve their group from SQL for selected scopes."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from inventory_query_scenario import (
    SqlCall,
    SqliteInventorySqlReader,
    inventory_query_rows,
    inventory_service_payload,
)

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.errors import ErrorCode
from api.rbac import Authorizer, Grant, Principal
from api.scope import Scope
from api.telemetry import ApiTelemetry
from intelligence.inventory.eol_repository import LocalEOLCatalogRepository
from intelligence.inventory.eol_review import CandidateResolver, EOLReviewService
from intelligence.inventory.fabric_contracts import (
    generation_qualified_inventory_contracts,
)
from intelligence.inventory.product_reader import InventorySqlReadPort
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
)
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService
from intelligence.inventory.sql_routing import SqlRoutedInventoryReadPort
from intelligence.lifecycle import EOLCatalog
from onboarding.service import SubscriptionOnboardingService

SUB_A = Scope.from_mapping({"subscription": ["sub-a"]})
SUB_B = Scope.from_mapping({"subscription": ["sub-b"]})
BOTH = Scope.from_mapping({"subscription": ["sub-a", "sub-b"]})
NOBODY = Scope.from_mapping({"subscription": ["sub-missing"]})
ALL = Scope.unrestricted()
NOW = datetime(2026, 12, 11, tzinfo=UTC)
TOKEN, READER_TOKEN = "lifecycle-operator-token", "lifecycle-reader-token"
OBSERVED_AT = "2026-12-01T00:00:00Z"


def _row(index: int, subscription: str, name: str | None, version: str | None) -> dict[str, Any]:
    base = dict(inventory_query_rows()[0])
    return {
        **base, "family": "os", "subscription_id": subscription,
        "tenant_id": f"tenant-{subscription}", "resource_group": "rg-1",
        "resource_name": f"vm-{index:03d}", "os_name": name, "os_version": version,
        "resource_id": (
            f"/subscriptions/{subscription}/resourceGroups/rg-1"
            f"/providers/microsoft.compute/virtualmachines/vm-{index:03d}"
        ),
    }


def _sample() -> list[dict[str, Any]]:
    specs = [
        ("sub-a", "Debian", "11"), ("sub-a", "Debian", "11"), ("sub-a", "Debian", "11"),
        ("sub-a", "Debian", "12"), ("sub-a", "Debian", "12"),
        ("sub-a", "Debian", "99"),  # unknown to the catalog
        ("sub-a", "Contoso OS", "1"),  # unknown, confirmed by operators in some tests
        ("sub-a", "debian", "11"),  # case-distinct group key
        ("sub-a", "", ""),  # blank identity => Unknown OS|Unknown
        ("sub-b", "Debian", "11"), ("sub-b", "Debian", "11"),
        ("sub-b", "Only B", "1"),
    ]
    rows = [_row(index, *spec) for index, spec in enumerate(specs)]
    rows[3]["observed_at"] = "2026-12-05T00:00:00Z"  # per-group max observation
    return rows


def _review_service(path: Path, clock: Any = None) -> EOLReviewService:
    def no_candidates(*_: Any) -> tuple[()]:
        return ()

    return EOLReviewService(
        LocalEOLCatalogRepository(path, base_catalog=EOLCatalog.default()),
        CandidateResolver(
            endoflife_fetch=no_candidates, official_vendor_fetch=no_candidates,
            web_search_fetch=no_candidates,
        ),
        clock=clock or (lambda: NOW),
    )


class SpyReader:
    def __init__(self, reader: SqliteInventorySqlReader) -> None:
        self.reader, self.endpoint, self.calls = reader, reader.endpoint, []

    def query(self, sql: str, parameters: tuple[Any, ...] = (), *, max_rows: int | None = None):
        self.calls.append(SqlCall(sql, tuple(parameters), max_rows))
        return self.reader.query(sql, parameters, max_rows=max_rows)


def _env(tmp_path: Path, rows: list[dict[str, Any]] | None = None, *, clock: Any = None,
         name: str = "eol.json") -> SimpleNamespace:
    """A selected SQL stage whose legacy snapshot is empty, beside an in-memory baseline."""
    rows = _sample() if rows is None else rows
    review = _review_service(tmp_path / name, clock)
    payload = {
        **inventory_service_payload(rows),
        "observed_at": OBSERVED_AT, "generation_id": "source-1", "query_version": "v1",
    }
    source = InventoryService(payload, eol_review=review)
    baseline = InventoryReadPort(source)
    sql = SqliteInventorySqlReader({
        "gen-1": rows,
        "gen-2": [{**row, "resource_id": row["resource_id"] + "-next", "os_name": "Other"}
                  for row in rows],
    })
    spy = SpyReader(sql)
    adapter = FabricSqlInventoryQueryAdapter(
        reader=spy, generation="gen-1", sql_generation_visibility_verifier=lambda _g: True
    )
    product = InventorySqlReadPort(adapter=adapter, source=InventoryReadPort(source))
    empty = InventoryReadPort(InventoryService({"observations": []}, eol_review=review))
    staged = SqlRoutedInventoryReadPort(lambda: product, review)
    return SimpleNamespace(
        rows=rows, review=review, source=source, baseline=baseline, sql=sql, spy=spy,
        staged=staged, empty=empty,
    )


def _keys(env: SimpleNamespace) -> list[str]:
    return [g["key"] for g in env.source.collection(ALL)["data"]["groups"]]


@pytest.mark.parametrize("scope", [SUB_A, SUB_B, BOTH, ALL, NOBODY])
def test_sql_lifecycle_review_equals_in_memory_for_every_group_and_scope(tmp_path, scope) -> None:
    env = _env(tmp_path)
    keys = [*_keys(env), "Missing|Missing", "Debian|13"]
    assert "Unknown OS|Unknown" in keys and "debian|11" in keys
    for key in keys:
        actual = env.staged.os_lifecycle_review(key, scope)
        expected = env.baseline.os_lifecycle_review(key, scope)
        assert (actual is None) == (expected is None), (key, scope)
        if actual is not None:
            assert actual.review == expected.review, key
            assert actual.observed_at == expected.observed_at == OBSERVED_AT


def test_review_states_cover_eol_approaching_unknown_and_confirmed(tmp_path) -> None:
    env = _env(tmp_path)
    def review(key: str) -> dict[str, Any]:
        return env.staged.os_lifecycle_review(key, SUB_A).review

    assert review("Debian|11")["classification"]["status"] == "EOL"
    assert review("Debian|12")["status"] == "catalog_hit"
    assert review("Debian|12")["classification"]["status"] == "Approaching EOL"
    unknown = review("Debian|99")
    assert unknown["status"] == "review_required"
    assert unknown["classification"]["status"] == "Unknown"

    contoso = review("Contoso OS|1")
    env.review.confirm(
        os_name="Contoso OS", os_version="1", normalized_os_key=contoso["normalized_os_key"],
        expected_revision=contoso["catalog_revision"], reviewer="operator",
        manual_date="2031-01-01",
    )
    confirmed = review("Contoso OS|1")
    assert confirmed["status"] == "catalog_hit"
    assert confirmed["classification"]["support_end"] == "2031-01-01"
    assert confirmed == env.baseline.os_lifecycle_review("Contoso OS|1", SUB_A).review
    # Blank names and versions keep their legacy identity.
    assert review("Unknown OS|Unknown") == env.baseline.os_lifecycle_review(
        "Unknown OS|Unknown", SUB_A
    ).review


def test_days_remaining_uses_the_request_time_clock(tmp_path) -> None:
    clock = [datetime(2026, 12, 11, tzinfo=UTC)]
    env = _env(tmp_path, clock=lambda: clock[0])
    first = env.staged.os_lifecycle_review("Debian|12", SUB_A).review["classification"]
    clock[0] = datetime(2027, 1, 1, tzinfo=UTC)
    later = env.staged.os_lifecycle_review("Debian|12", SUB_A).review["classification"]
    assert first["days_remaining"] - later["days_remaining"] == 21
    assert later == env.baseline.os_lifecycle_review("Debian|12", SUB_A).review["classification"]


def test_unknown_and_foreign_groups_are_not_found_and_never_widen(tmp_path) -> None:
    env = _env(tmp_path)
    for key in ("Missing|Missing", "Only B|1", "Debian|13"):
        assert env.staged.os_lifecycle_review(key, SUB_A) is None
        assert env.staged.os_lifecycle_group(key, SUB_A) is None
    assert env.staged.os_lifecycle_review("Only B|1", SUB_B) is not None
    assert env.staged.os_lifecycle_review("Only B|1", NOBODY) is None
    # gen-2 holds Other|... rows for every machine and must never be visible.
    assert env.staged.os_lifecycle_review("Other|11", ALL) is None
    for call in env.spy.calls:
        assert call.parameters[0] == "gen-1"
        assert "[subscription_scope_key]" in call.sql or call.parameters[1:2] == ("os",)


def test_group_identity_matches_the_in_memory_detail_for_confirmation(tmp_path) -> None:
    env = _env(tmp_path)
    for key in _keys(env):
        group = env.staged.os_lifecycle_group(key, SUB_A)
        expected = env.baseline.os_lifecycle_group(key, SUB_A)
        assert group == expected, key


@pytest.mark.parametrize("column", ["os_name", "os_version"])
@pytest.mark.parametrize("value", ["Débian", "Debian ", " Debian", "Debian™", "Stra\u00dfe", "Debian\u200b"])
def test_non_ascii_or_padded_group_text_equals_the_in_memory_group(tmp_path, column, value) -> None:
    rows = _sample()
    rows[0] = {**rows[0], column: value}
    env = _env(tmp_path, rows)
    for key in [*_keys(env), "Debian|12"]:
        for read in (env.staged.os_lifecycle_review, env.staged.os_lifecycle_group):
            actual, expected = read(key, SUB_A), getattr(env.baseline, read.__name__)(key, SUB_A)
            assert actual == expected, key


@pytest.mark.parametrize("scope", [
    SUB_A,
    Scope.from_mapping({"subscription": ["sub-a"], "environment": ["pr\u00f6d"]}),
])
def test_non_ascii_requests_are_served_from_sql_like_the_in_memory_service(tmp_path, scope) -> None:
    env = _env(tmp_path)
    for key in ("Débian|11", "Debian|11", "Debian™|11"):
        assert env.staged.os_lifecycle_review(key, scope) == env.baseline.os_lifecycle_review(
            key, scope
        )
        assert env.staged.os_lifecycle_group(key, scope) == env.baseline.os_lifecycle_group(
            key, scope
        )
    assert env.spy.calls


@pytest.mark.parametrize(("tamper", "key"), [
    ("DELETE FROM {table} WHERE {gen} AND resource_id LIKE '%vm-000'", "Debian|11"),
    (
        (
            "UPDATE {table} SET observed_at = '2026-12-09T00:00:00Z' "
            "WHERE {gen} AND resource_id LIKE '%vm-000'"
        ),
        "Debian|11",
    ),
    ("UPDATE {table} SET os_version = '12' WHERE {gen} AND resource_id LIKE '%vm-005'", "Debian|99"),
    ("UPDATE {table} SET os_version = '12' WHERE {gen} AND resource_id LIKE '%vm-005'", "Debian|12"),
])
def test_sql_source_mismatch_fails_closed(tmp_path, tamper, key) -> None:
    env = _env(tmp_path)
    table = generation_qualified_inventory_contracts()["inventory/os_observations"].table_name
    env.sql.connection.execute(
        tamper.format(table=f'dbo."{table}"', gen="product_generation_id = 'gen-1'")
    )
    for read in (env.staged.os_lifecycle_review, env.staged.os_lifecycle_group):
        with pytest.raises(InventoryQueryUnavailableError):
            read(key, SUB_A)


def test_each_request_is_one_bounded_sql_query(tmp_path) -> None:
    env = _env(tmp_path)
    for read in (env.staged.os_lifecycle_review, env.staged.os_lifecycle_group):
        env.spy.calls.clear()
        assert read("Debian|11", SUB_A) is not None
        assert read("Missing|Missing", SUB_A) is None
        assert len(env.spy.calls) == 2
        assert all(call.max_rows for call in env.spy.calls)
        assert all(call.sql.count("?") == len(call.parameters) for call in env.spy.calls)


def _client(env: SimpleNamespace, port: Any, *, legacy_raises: bool) -> TestClient:
    def inventory_provider():
        if legacy_raises:
            raise AssertionError("the in-memory inventory service must not be resolved")
        return env.source

    context = ApiContext(
        onboarding=SubscriptionOnboardingService(Path("unused-onboarding")),
        authenticator=StaticTokenAuthenticator({
            TOKEN: Principal(subject="operator@example.com", grants=(Grant("admin"),)),
            READER_TOKEN: Principal(
                subject="reader@example.com",
                grants=(Grant("reader", Scope.from_mapping({"subscription": ["sub-a"]})),),
            ),
        }),
        authorizer=Authorizer(), telemetry=ApiTelemetry(),
        inventory_provider=inventory_provider,
        inventory_read_port_provider=lambda: port,
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


def _path(key: str, suffix: str = "lifecycle") -> str:
    return f"/api/v1/inventory/os/{key.replace('|', '%7C').replace(' ', '%20')}/{suffix}"


def _headers(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_lifecycle_get_route_is_byte_identical_and_needs_no_snapshot(tmp_path) -> None:
    sql_env = _env(tmp_path, name="sql.json")
    old_env = _env(tmp_path, name="old.json")
    sql_client = _client(sql_env, sql_env.staged, legacy_raises=True)
    old_client = _client(old_env, old_env.baseline, legacy_raises=False)
    for key in [*_keys(sql_env), "Missing|Missing", "Only B|1"]:
        for params in ({"subscription": "sub-a"}, {"subscription": "sub-b"}):
            actual = sql_client.get(_path(key), params=params, headers=_headers())
            expected = old_client.get(_path(key), params=params, headers=_headers())
            assert actual.status_code == expected.status_code, (key, params)
            body, wanted = actual.json(), expected.json()
            for payload in (body, wanted):
                payload.get("meta", {}).pop("correlation_id", None)
                payload.get("error", {}).get("details", {}).pop("correlation_id", None)
            assert body == wanted, (key, params)


def test_lifecycle_confirm_route_keeps_authorization_conflicts_and_not_found(tmp_path) -> None:
    env = _env(tmp_path)
    client = _client(env, env.staged, legacy_raises=True)
    params = {"subscription": "sub-a"}
    review = client.get(_path("Contoso OS|1"), params=params, headers=_headers()).json()["data"]
    body = {
        "normalized_os_key": review["normalized_os_key"],
        "expected_revision": review["catalog_revision"], "manual_date": "2031-01-01",
    }
    confirm = _path("Contoso OS|1", "lifecycle/confirm")
    assert client.post(confirm, json=body, params=params).status_code == 401
    assert client.post(
        confirm, json=body, params=params, headers=_headers(READER_TOKEN)
    ).status_code == 403
    assert client.post(
        _path("Missing|Missing", "lifecycle/confirm"), json=body, params=params,
        headers=_headers(),
    ).status_code == 404
    wrong = client.post(
        confirm, json={**body, "normalized_os_key": "contoso os|2"}, params=params,
        headers=_headers(),
    )
    assert wrong.status_code == 400
    assert wrong.json()["error"]["message"] == "normalized_os_key must exactly match the reviewed OS"
    assert env.review.catalog().revision == review["catalog_revision"]

    created = client.post(confirm, json=body, params=params, headers=_headers())
    assert created.status_code == 200, created.text
    assert created.json()["data"]["status"] == "confirmed"
    stale = client.post(confirm, json=body, params=params, headers=_headers())
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == ErrorCode.CONFLICT
    reviewed = client.get(_path("Contoso OS|1"), params=params, headers=_headers()).json()["data"]
    assert reviewed["status"] == "catalog_hit"


def test_lifecycle_routes_return_sanitized_503_on_mismatch_without_mutating(tmp_path) -> None:
    env = _env(tmp_path)
    table = generation_qualified_inventory_contracts()["inventory/os_observations"].table_name
    env.sql.connection.execute(
        f"DELETE FROM dbo.\"{table}\" WHERE product_generation_id = 'gen-1' "
        "AND resource_id LIKE '%vm-006'"
    )
    client = _client(env, env.staged, legacy_raises=True)
    params = {"subscription": "sub-a"}
    revision = env.review.catalog().revision
    got = client.get(_path("Contoso OS|1"), params=params, headers=_headers())
    posted = client.post(
        _path("Contoso OS|1", "lifecycle/confirm"), params=params, headers=_headers(),
        json={"normalized_os_key": "contoso os|1", "expected_revision": revision,
              "manual_date": "2031-01-01"},
    )
    for response in (got, posted):
        assert response.status_code == 503, response.text
        error = response.json()["error"]
        assert error["code"] == ErrorCode.PROVIDER_UNAVAILABLE
        assert error["details"]["capability"] == "inventory"
        assert "differs" not in response.text
    assert env.review.catalog().revision == revision
