"""SQL-routed answers for unattributable and environment scope dimensions.

Every dimension no inventory row attributes must match nothing in the families it cannot
attribute (never widen to the subscription), ``environment`` is compared in SQL for OS and
software rows only, and every cache is keyed by the full effective scope. The #490/#492
characterization tests lock the outcomes; these tests lock the SQL design behind them.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from inventory_scope_routes import build_client, call, route_shapes
from inventory_scope_scenario import (
    SCOPE_NAMES,
    VM_PROD,
    estate,
    observe,
    scope_for,
)
from inventory_served_parity import routed_port
from test_inventory_generation_reconcile import _checked
from test_inventory_sql_routing import _staged, product

from api.scope import Scope
from intelligence.inventory import query_adapter
from intelligence.inventory.generation_reconcile import reconcile_generation
from intelligence.inventory.query_adapter import (
    InventoryQueryUnavailableError,
    environment_pushdown,
    environment_text_comparable,
)
from intelligence.inventory.scope_attribution import UNATTRIBUTABLE_DIMENSIONS
from intelligence.inventory.scope_predicate import (
    scope_cache_key,
    scope_environment_selected,
    scope_environment_values_sql_comparable,
    scope_predicate,
    scope_row_matches,
)
from intelligence.inventory.sql_routing import inventory_sql_scope_eligible

__all__ = ["estate", "product"]

OBSERVATION_TABLE = re.compile(r"_observations")
EXTRA_SCOPES = {
    "mixed-case-multi-value": {"subscription": ["  SUB-A "], "environment": [" PROD ", "Dev"]},
    "two-subscriptions-environment-owner": {
        "subscription": ["sub-a", "sub-b"], "environment": ["prod"], "owner": ["x"],
    },
    "padded-tab-unknown-environment": {"environment": ["  UNKNOWN\t"]},
    "many-unattributable": {
        "business_service": ["a", "b"], "criticality": ["high"], "application": ["x"],
    },
    "subscription-region": {"subscription": ["sub-a"], "region": ["eastus"]},
}
UNATTRIBUTABLE_SCOPES = {
    "business-service": {"business_service": ["payroll"]},
    "subscription-business-service": {"subscription": ["sub-a"], "business_service": ["payroll"]},
    "connection": {"subscription_connection": ["demo"]},
    "environment-owner": {"environment": ["prod"], "owner": ["finance"]},
}


# --- the predicate -----------------------------------------------------------------------


@pytest.mark.parametrize("dimension", sorted(UNATTRIBUTABLE_DIMENSIONS))
@pytest.mark.parametrize("family", ["os", "software", "paas"])
def test_an_unattributable_dimension_is_constant_false_never_ignored(dimension, family):
    scope = Scope.from_mapping({"subscription": ["sub-a"], dimension: ["x"]})
    predicate = scope_predicate(scope, family)
    assert predicate.never and predicate.parameters == ()


def test_environment_is_constant_false_for_paas_and_a_lowered_trimmed_match_for_os_and_software():
    scope = Scope.from_mapping({"environment": [" PROD ", "dev"]})
    assert scope_predicate(scope, "paas").never
    for family in ("os", "software"):
        predicate = scope_predicate(scope, family)
        assert not predicate.never
        assert "LOWER(LTRIM(RTRIM([environment])))" in predicate.clause
        assert predicate.parameters == ("dev", "prod")


def test_dimensions_are_anded_and_values_within_a_dimension_are_ored():
    scope = Scope.from_mapping({"subscription": ["B", "a"], "environment": ["prod", "dev"]})
    predicate = scope_predicate(scope, "os")
    assert predicate.clause.count(" IN (?, ?)") == 2 and " AND " in predicate.clause
    assert predicate.parameters == ("a", "b", "dev", "prod")
    # PaaS only attributes the subscription.
    assert scope_predicate(Scope.from_mapping({"subscription": ["a"]}), "paas").parameters == ("a",)


def test_unsatisfiable_scopes_match_nothing_and_unconstrained_scopes_have_no_clause():
    disjoint = Scope.from_mapping({"subscription": ["a"]}).intersect(
        Scope.from_mapping({"subscription": ["b"]})
    )
    assert all(scope_predicate(disjoint, f).never for f in ("os", "software", "paas"))
    assert scope_predicate(Scope.unrestricted(), "os").conditions() == []
    with pytest.raises(ValueError):
        scope_predicate(Scope.unrestricted(), "unknown")  # type: ignore[arg-type]


def test_cache_keys_distinguish_every_dimension_and_value():
    scopes = [
        Scope.from_mapping({"subscription": ["sub-a"]}),
        Scope.from_mapping({"subscription": ["sub-a"], "business_service": ["x"]}),
        Scope.from_mapping({"subscription": ["sub-a"], "environment": ["prod"]}),
        Scope.from_mapping({"subscription": ["sub-a"], "environment": ["dev"]}),
        Scope.from_mapping({"subscription": ["sub-a"], "business_service": ["y"]}),
    ]
    assert len({scope_cache_key(scope) for scope in scopes}) == len(scopes)
    assert scope_cache_key(Scope.from_mapping({"subscription": [" SUB-A "]})) == scope_cache_key(
        scopes[0]
    )


def test_environment_text_sql_cannot_casefold_is_matched_in_python():
    assert scope_environment_values_sql_comparable(Scope.from_mapping({"environment": ["prod"]}))
    assert not scope_environment_values_sql_comparable(
        Scope.from_mapping({"environment": ["pr\u00f6d"]})
    )
    assert scope_environment_selected(Scope.from_mapping({"environment": ["prod"]}))
    assert not scope_environment_selected(
        Scope.from_mapping({"environment": ["prod"], "owner": ["x"]})
    )
    # The environment clause is left out of SQL, and the row matcher decides instead.
    scope = Scope.from_mapping({"subscription": ["sub-a"], "environment": ["pr\u00f6d"]})
    assert "environment" not in scope_predicate(scope, "os", environment=False).clause
    assert "environment" in scope_predicate(scope, "os").clause
    row = {"subscription_id": " SUB-A ", "environment": "  PR\u00d6D\u00a0", "row_origin": "os"}
    assert scope_row_matches(scope, row)
    assert not scope_row_matches(scope, {**row, "environment": "prod"})
    assert not scope_row_matches(scope, {**row, "row_origin": "resource"})  # paas has no environment
    assert scope_row_matches(scope, {**row, "environment": ""}) is False
    for name in SCOPE_NAMES:
        # Every server-derived scope, even an unsatisfiable one, is answered from SQL.
        assert inventory_sql_scope_eligible(scope_for(name)) is True, name
    assert inventory_sql_scope_eligible(Scope.from_mapping({"environment": ["pr\u00f6d"]}))


class _CountReader:
    def __init__(self, unsafe: int):
        self.unsafe, self.calls = unsafe, 0
        self.endpoint = SimpleNamespace(schema="dbo")
        self.environment_comparable: dict[str, bool] = {}

    def query(self, sql, parameters=(), *, max_rows=None):
        self.calls += 1
        return [{"unsafe_count": self.unsafe}]


def test_stored_environment_text_sql_cannot_compare_is_detected_once_per_generation():
    clean, dirty = _CountReader(0), _CountReader(2)
    environment = Scope.from_mapping({"environment": ["prod"]})
    assert environment_text_comparable(clean, "gen-1") and environment_text_comparable(clean, "gen-1")
    assert clean.calls == 1
    assert environment_pushdown(clean, "gen-1", environment)
    assert not environment_pushdown(dirty, "gen-1", environment)
    # A non-ASCII request value never asks: it is matched in Python regardless.
    asked = dirty.calls
    assert not environment_pushdown(
        _CountReader(0), "gen-1", Scope.from_mapping({"environment": ["pr\u00f6d"]})
    )
    assert dirty.calls == asked
    # Scopes that do not compare environment text never ask.
    for dims in ({}, {"subscription": ["a"]}, {"environment": ["prod"], "owner": ["x"]}):
        assert environment_pushdown(dirty, "gen-1", Scope.from_mapping(dims))
    assert dirty.calls == 1


def test_an_environment_scope_is_answered_from_sql_never_from_memory(estate):
    port = routed_port(estate)
    scope = Scope.from_mapping({"subscription": ["sub-a"], "environment": ["prod"]})
    assert port.list_resources(scope)["resources"] == estate.local.list_resources(scope)["resources"]
    assert port.os_collection(scope)["data"] == estate.local.os_collection(scope)["data"]
    assert port.list_containment(scope) == estate.local.list_containment(scope)


# --- parity with the in-memory service on every route ---------------------------------------


@pytest.mark.parametrize("name", EXTRA_SCOPES)
def test_extra_scope_shapes_answer_like_the_in_memory_service(estate, tmp_path, name):
    dimensions = EXTRA_SCOPES[name]
    scope = Scope.from_mapping(dimensions)
    memory = observe(estate.local, estate.legacy, scope)
    routed = observe(_staged(estate), estate.legacy, scope)
    assert routed == memory
    assert route_shapes(estate, estate.local, dimensions, tmp_path / "m") == route_shapes(
        estate, _staged(estate), dimensions, tmp_path / "r"
    )


def test_mixed_case_multi_value_environment_matches_exactly_the_in_memory_rows(estate):
    scope = Scope.from_mapping(EXTRA_SCOPES["mixed-case-multi-value"])
    routed = observe(_staged(estate), estate.legacy, scope)
    assert routed["resources"] == ["vm-caps", "vm-dev", "vm-prod"]
    assert routed["family_facets"] == {"os": 3}


@pytest.mark.parametrize("name", UNATTRIBUTABLE_SCOPES)
def test_unattributable_scopes_read_no_observation_rows(estate, name):
    port = _staged(estate)
    estate.provider()  # reconcile first so only the request's own SQL is counted
    scope = Scope.from_mapping(UNATTRIBUTABLE_SCOPES[name])
    estate.sql.calls.clear()
    port.list_resources(scope)
    port.list_resources(scope, family="paas")
    port.list_all_resources(scope)
    port.export_rows(scope)
    port.os_collection(scope)
    port.paas_collection(scope)
    port.narrative(scope)
    port.list_containment(scope)
    assert port.get_resource(scope, VM_PROD) is None
    assert port.resolve_asset(scope, VM_PROD).resource is None
    assert port.os_detail("Windows Server|2022", scope) is None
    assert port.paas_detail("microsoft.web:sites|Unknown|Unknown", scope) is None
    assert port.software_detail("Example App", "1.0", scope) is None
    assert [sql for sql, _, _ in estate.sql.calls if OBSERVATION_TABLE.search(sql)] == []


def test_environment_scopes_never_read_paas_rows_but_compare_os_rows_in_sql(estate):
    port = _staged(estate)
    estate.provider()
    scope = Scope.from_mapping({"environment": ["prod"]})
    estate.sql.calls.clear()
    port.paas_collection(scope)
    assert not estate.sql.calls
    assert port.list_resources(scope)["total"] == 3
    # Only the one-time stored-text safety check (no longer pre-warmed by a reconciliation)
    # and the facet aggregate lack the scope predicate; the OS count and page queries carry it.
    os_sql = [
        sql for sql, _, _ in estate.sql.calls
        if "os_observations" in sql and "[unsafe_count]" not in sql and "[facet_source]" not in sql
    ]
    assert os_sql and all("LOWER(LTRIM(RTRIM([environment])))" in sql for sql in os_sql)


# --- the cache keys ---------------------------------------------------------------------------


def test_availability_counts_are_keyed_by_the_full_effective_scope(estate):
    availability = _checked(estate).adapter._family_availability_provider
    scopes = [
        Scope.from_mapping({"subscription": ["sub-a"]}),
        Scope.from_mapping({"subscription": ["sub-a"], "business_service": ["x"]}),
        Scope.from_mapping({"subscription": ["sub-a"], "environment": ["prod"]}),
        # Same satisfiability and subscription as the entries above, different values.
        Scope.from_mapping({"subscription": ["sub-a"], "environment": ["dev"]}),
    ]
    generation = estate.product.generation
    for scope in scopes:
        availability(scope, generation)  # a shared entry would raise a count mismatch
        availability(scope, generation)
    assert set(availability._counts) == {scope_cache_key(scope) for scope in scopes}


def test_aggregate_memo_is_keyed_by_the_full_effective_scope(estate):
    served = estate.provider()
    served.memo._entries.clear()  # reconciliation warms the memo for its own probe scopes
    scopes = [
        Scope.from_mapping({"subscription": ["sub-a"]}),
        Scope.from_mapping({"subscription": ["sub-a"], "business_service": ["x"]}),
        Scope.from_mapping({"subscription": ["sub-a"], "environment": ["prod"]}),
    ]
    pages = [served.list_resources(scope, limit=50) for scope in scopes]
    keys = {key[1] for key in served.memo._entries if key[0] == "facets"}
    assert keys == {scope_cache_key(scope) for scope in scopes}
    assert [page["total"] for page in pages] == [
        len(estate.local.list_resources(scope)["resources"]) for scope in scopes
    ] == [6, 0, 2]


# --- 404s ---------------------------------------------------------------------------------------


def _body(response):
    error = response.json()["error"]
    return response.status_code, {
        **error, "details": {k: v for k, v in error["details"].items() if k != "correlation_id"},
    }


@pytest.mark.parametrize("dimensions", [
    {"business_service": ["payroll"]},
    {"subscription": ["sub-a"], "business_service": ["payroll"]},
])
@pytest.mark.parametrize("existing,absent", [
    ("asset-vm-prod", "asset-absent"),
    ("os-detail", "os-detail-absent"),
    ("paas-detail", "paas-detail-absent"),
    ("software-detail", "software-detail-absent"),
])
def test_existing_but_out_of_scope_and_absent_lookups_return_the_identical_404(
    estate, tmp_path, dimensions, existing, absent
):
    client = build_client(estate, _staged(estate), export_root=tmp_path)
    left, right = (call(client, route, dimensions) for route in (existing, absent))
    assert left.status_code == right.status_code == 404
    assert _body(left) == _body(right)


@pytest.mark.parametrize("existing,absent", [
    ("asset-vm-b", "asset-absent"),
    ("asset-site-a", "asset-absent"),
    ("paas-detail", "paas-detail-absent"),
])
def test_environment_scope_excludes_paas_and_other_environments_like_absent_assets(
    estate, tmp_path, existing, absent
):
    client = build_client(estate, _staged(estate), export_root=tmp_path)
    dimensions = {"subscription": ["sub-a"], "environment": ["dev"]}
    left, right = (call(client, route, dimensions) for route in (existing, absent))
    assert left.status_code == right.status_code == 404
    assert _body(left) == _body(right)


# --- reconciliation ---------------------------------------------------------------------------


def test_reconciliation_probes_one_unattributable_and_one_environment_scope(estate):
    assert reconcile_generation(_checked(estate)).dimension_probe_count == 2


def _widening_predicate(drop: frozenset[str]):
    real = query_adapter.scope_predicate

    def broken(scope, family, **kwargs):
        kept = {k: sorted(v) for k, v in scope.dimensions.items() if k not in drop}
        return real(Scope.from_mapping(kept), family, **kwargs)

    return broken


@pytest.mark.parametrize("dropped,probe", [
    (UNATTRIBUTABLE_DIMENSIONS, "unattributable"),
    (frozenset({"environment"}), "environment"),
])
def test_reconciliation_catches_a_sql_predicate_that_ignores_a_dimension(
    estate, monkeypatch, dropped, probe
):
    checked = _checked(estate)
    assert reconcile_generation(checked).dimension_probe_count == 2
    monkeypatch.setattr(query_adapter, "scope_predicate", _widening_predicate(frozenset(dropped)))
    # The unrestricted and subscription steps cannot see this divergence: only the probes can.
    with pytest.raises(InventoryQueryUnavailableError, match="differs|mismatch"):
        reconcile_generation(checked)
