"""Characterize today's inventory scope behaviour across both implementations.

These tests lock observable outcomes only. They exist so that moving scopes with
environment, business_service, connection and similar dimensions off the in-memory
``InventoryService`` onto SQL cannot silently change what a caller sees. Expected
values live in ``fixtures/inventory_scope_characterization.json``; a legitimate
behaviour change must update that file visibly in review.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from inventory_scope_scenario import (
    SCOPE_NAMES,
    SQL_SERVED,
    SUB_1,
    SUB_2,
    UBUNTU_KEY,
    VM_B,
    arm,
    estate,
    observe,
    scope_for,
)
from test_inventory_sql_routing import _staged, product

from api.scope import Scope
from intelligence.inventory.mapping_repository import SoftwareMappingRepository
from intelligence.inventory.mapping_service import MappingReadService
from intelligence.inventory.models import ResourceObservation
from intelligence.inventory.query_adapter import InventoryQueryUnavailableError
from intelligence.inventory.service import InventoryService
from operations.service_reliability import authorized_components

__all__ = ["estate", "product"]

GOLDEN = json.loads(
    (Path(__file__).parent / "fixtures" / "inventory_scope_characterization.json").read_text()
)
IMPLEMENTATIONS = ("in-memory", "sql-routed")
NOT_ATTRIBUTABLE = (
    "business_service", "subscription_connection", "application", "owner", "support_team",
    "region", "criticality",
)
EMPTY = {
    "resources": [], "total": 0, "family_facets": {}, "os_groups": {}, "paas_groups": {},
    "software_groups": {}, "details": {
        "os": None, "ubuntu": None, "paas": None, "sql": None, "software": None,
    }, "narrative": [0, 0, 0], "export": [], "lifecycle_review": None,
}


def _port(name, estate):
    return estate.local if name == "in-memory" else _staged(estate)


def _sql_pages(estate, port, scope):
    before = len(estate.sql.calls)
    result = port.list_resources(scope)
    return result, len(estate.sql.calls) - before


def test_golden_covers_every_scope_name():
    assert set(GOLDEN) == set(SCOPE_NAMES)


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
@pytest.mark.parametrize("name", SCOPE_NAMES)
def test_every_scope_outcome_matches_the_locked_golden(estate, implementation, name):
    port = _port(implementation, estate)
    assert observe(port, estate.legacy, scope_for(name)) == GOLDEN[name]


@pytest.mark.parametrize("name", SCOPE_NAMES)
def test_sql_serves_every_satisfiable_scope_and_unattributable_ones_issue_no_sql(estate, name):
    scope = scope_for(name)
    port = _staged(estate)
    estate.provider()  # reconcile the generation first so only the request's SQL is counted
    routed, sql_calls = _sql_pages(estate, port, scope)
    expected = estate.local.list_resources(scope)
    if name in SQL_SERVED:
        assert routed["source_engine"].endswith("FabricSqlInventoryQueryAdapter")
        assert {key: routed[key] for key in expected} == expected
        if set(scope.dimensions) & set(NOT_ATTRIBUTABLE):
            assert sql_calls == 0  # nothing attributes the dimension: empty without SQL
        else:
            assert sql_calls > 0
    else:
        # Only unsatisfiable scopes stay with the in-memory service, never reaching SQL.
        assert sql_calls == 0
        assert routed == expected


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
@pytest.mark.parametrize("dimension", NOT_ATTRIBUTABLE)
def test_dimensions_with_no_published_attribution_match_nothing_in_any_family(
    estate, implementation, dimension
):
    port = _port(implementation, estate)
    outcome = observe(port, estate.legacy, Scope.from_mapping({dimension: ["x"]}))
    assert {key: outcome[key] for key in EMPTY} == EMPTY
    # ... and the combination with a populated subscription cannot widen it.
    both = observe(
        port, estate.legacy, Scope.from_mapping({"subscription": ["sub-a"], dimension: ["x"]})
    )
    assert {key: both[key] for key in EMPTY} == EMPTY


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_only_connection_is_qualified_unsupported_and_warned(estate, implementation):
    port = _port(implementation, estate)
    for name in SCOPE_NAMES:
        scope = scope_for(name)
        outcome = observe(port, estate.legacy, scope)
        has_connection = "subscription_connection" in scope.dimensions
        qualification = outcome["scope_qualification"]
        assert (qualification["status"] == "unsupported") is has_connection, name
        warned = any("connection attribution" in w or "trusted connection" in w
                     for w in outcome["warnings"])
        assert warned is has_connection, name
        if has_connection:
            assert qualification == {
                "status": "unsupported", "unsupported_dimensions": ["subscription_connection"],
                "reason": "connection_attribution_unavailable",
            }


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_environment_scope_matches_os_and_software_rows_and_excludes_paas(
    estate, implementation
):
    port = _port(implementation, estate)
    outcome = observe(port, estate.legacy, scope_for("env-prod"))
    assert outcome["resources"] == ["vm-b", "vm-caps", "vm-prod"]
    assert outcome["family_facets"] == {"os": 3}
    assert outcome["paas_groups"] == {}
    assert outcome["details"]["paas"] is None
    assert outcome["narrative"] == [3, 2, 0]  # OS machines, software installs, PaaS resources
    # PaaS tags carry environment=prod, yet PaaS rows publish no environment attribute.
    unrestricted = observe(port, estate.legacy, scope_for("unrestricted"))
    assert {"site-a", "site-b"} <= set(unrestricted["resources"])
    assert not {"site-a", "site-b", "sql-a"} & set(outcome["resources"])


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_scope_values_are_trimmed_and_casefolded_and_blanks_are_ignored(estate, implementation):
    port = _port(implementation, estate)
    resources = {
        name: observe(port, estate.legacy, scope_for(name))["resources"] for name in SCOPE_NAMES
    }
    assert resources["sub-a-padded-upper"] == resources["sub-a"] == resources["mixed-blank"]
    assert resources["blank-only"] == resources["unrestricted"]
    assert resources["env-padded-upper"] == resources["env-prod"]
    # A stored "PROD" and a stored literal "Unknown" are both matched case-insensitively.
    assert "vm-caps" in resources["env-prod"]
    assert resources["env-unknown"] == ["vm-unknown"]


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_values_within_a_dimension_are_or_and_dimensions_are_and(estate, implementation):
    port = _port(implementation, estate)

    def names(name):
        return set(observe(port, estate.legacy, scope_for(name))["resources"])

    assert names("env-prod-or-dev") == names("env-prod") | names("env-dev")
    assert names("sub-a-or-b") == names("sub-a") | names("sub-b")
    assert names("sub-a-or-absent") == names("sub-a")
    assert names("sub-a-env-prod-or-dev") == names("sub-a") & names("env-prod-or-dev")
    assert names("sub-a-or-b-env-prod") == names("env-prod")
    assert names("sub-b-env-dev") == set()
    assert names("env-business-service") == names("sub-a-business-service") == set()


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_disjoint_scope_is_empty_supported_and_never_reaches_sql(estate, implementation):
    port = _port(implementation, estate)
    for name in ("disjoint-subscription", "disjoint-subscription-with-env"):
        scope = scope_for(name)
        assert not scope.is_satisfiable()
        before = len(estate.sql.calls)
        outcome = observe(port, estate.legacy, scope)
        assert {key: outcome[key] for key in EMPTY} == EMPTY
        assert outcome["scope_qualification"]["status"] == "supported"
        assert len(estate.sql.calls) == before


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_absent_and_out_of_scope_lookups_are_indistinguishable(estate, implementation):
    port = _port(implementation, estate)
    sub_a, sub_b, env_dev = (scope_for(n) for n in ("sub-a", "sub-b", "env-dev"))
    absent_asset = arm("sub-a", "rg-9", "Microsoft.Compute/virtualMachines", "nope")
    # The asset exists, but in another subscription.
    assert port.resolve_asset(sub_a, VM_B) == port.resolve_asset(sub_a, absent_asset)
    assert port.resolve_asset(sub_a, VM_B).resource is None
    assert port.get_resource(sub_a, VM_B) is None
    # Existing groups, hidden by scope, answer exactly like a group that never existed.
    assert port.os_detail(UBUNTU_KEY, sub_b, offset=0, limit=10) is None
    assert port.os_detail("Nope|0", sub_b, offset=0, limit=10) is None
    assert port.paas_detail("microsoft.sql:servers|Unknown|Unknown", sub_b) is None
    assert port.paas_detail("microsoft.none:none|Unknown|Unknown", sub_b) is None
    assert port.software_detail("Example App", "1.0", env_dev, offset=0, limit=10) is not None
    assert port.software_detail("Example App", "9.9", env_dev, offset=0, limit=10) is None
    assert port.software_detail("Example App", "1.0", scope_for("env-unknown")) is None
    assert port.os_lifecycle_review(UBUNTU_KEY, sub_b) is None
    assert port.os_lifecycle_review("Nope|0", sub_b) is None


def test_sql_failure_is_unavailable_for_sql_served_scopes_and_never_an_empty_answer(estate):
    port = _staged(estate)
    estate.sql.failure = OSError("Server=tcp:secret-host.example")
    for name in SCOPE_NAMES:
        scope = scope_for(name)
        if name in SQL_SERVED:
            with pytest.raises(InventoryQueryUnavailableError):
                port.list_resources(scope)
        else:
            # Representable only in memory: no SQL dependency, so no 'unavailable' outcome.
            assert port.list_resources(scope) == estate.local.list_resources(scope)


def mapping_repository():
    repository = SoftwareMappingRepository()
    for name, predicate in (
        ("global", {}),
        ("sub-a", {"subscription": ["sub-a"]}),
        ("sub-b", {"subscription": ["sub-b"]}),
        ("env-prod", {"environment": ["prod"]}),
        ("env-dev", {"environment": ["dev"]}),
        ("bs-payroll", {"business_service": ["payroll"]}),
        ("bs-other", {"business_service": ["other"]}),
        ("conn-demo", {"subscription_connection": ["demo"]}),
        ("sub-a-env-prod", {"subscription": ["sub-a"], "environment": ["prod"]}),
    ):
        repository.suggest(
            raw_name=name, raw_version="1.0", publisher="Acme", canonical_name=name.title(),
            canonical_version="1.0", confidence=0.8, provenance={"model": "m"},
            source_timestamp="2026-08-26T00:00:00Z", scope_predicate=predicate,
        )
    return repository


# A mapping is visible unless some dimension both scopes constrain has no value in common.
MAPPING_VISIBILITY = {
    "unrestricted": {
        "bs-other", "bs-payroll", "conn-demo", "env-dev", "env-prod", "global", "sub-a",
        "sub-a-env-prod", "sub-b",
    },
    "sub-a": {
        "bs-other", "bs-payroll", "conn-demo", "env-dev", "env-prod", "global", "sub-a",
        "sub-a-env-prod",
    },
    "sub-absent": {
        "bs-other", "bs-payroll", "conn-demo", "env-dev", "env-prod", "global",
    },
    "env-prod": {
        "bs-other", "bs-payroll", "conn-demo", "env-prod", "global", "sub-a", "sub-a-env-prod",
        "sub-b",
    },
    "business-service": {
        "bs-payroll", "conn-demo", "env-dev", "env-prod", "global", "sub-a", "sub-a-env-prod",
        "sub-b",
    },
    "connection": {
        "bs-other", "bs-payroll", "conn-demo", "env-dev", "env-prod", "global", "sub-a",
        "sub-a-env-prod", "sub-b",
    },
    "sub-a-env-dev": {
        "bs-other", "bs-payroll", "conn-demo", "env-dev", "global", "sub-a",
    },
    "owner": {
        "bs-other", "bs-payroll", "conn-demo", "env-dev", "env-prod", "global", "sub-a",
        "sub-a-env-prod", "sub-b",
    },
}


@pytest.mark.parametrize("source", ["mapping-service", "in-memory-service"])
@pytest.mark.parametrize("name", MAPPING_VISIBILITY)
def test_mapping_review_is_visible_by_scope_overlap_even_when_observations_are_empty(
    estate, source, name
):
    repository = mapping_repository()
    service = (
        MappingReadService(repository) if source == "mapping-service"
        else InventoryService(estate.legacy.snapshot, mapping_repository=repository).mapping_service
    )
    scope = scope_for(name)
    visible = {
        item["raw_name"] for item in service.mapping_collection(scope)["data"]["mappings"]
    }
    assert visible == MAPPING_VISIBILITY[name]


def test_mapping_visibility_can_outlive_empty_observations(estate):
    scope = scope_for("business-service")
    observed = observe(estate.local, estate.legacy, scope)
    visible = MappingReadService(mapping_repository()).mapping_collection(scope)
    assert observed["software_groups"] == {} and observed["resources"] == []
    assert visible["total"] == len(MAPPING_VISIBILITY["business-service"]) > 0


def _component(identity, subscription, tags):
    return ResourceObservation(
        resource_id=identity, resource_name=identity.rsplit("/", 1)[1],
        resource_type="microsoft.insights/components", family="paas", tenant_id="tenant",
        subscription_id=subscription, resource_group="apps", location="eastus",
        observed_at="2026-12-01T00:00:00Z", ingestion_run_id="run", source_type="arg",
        source_table="Resources", tags=tags,
    )


def component_observations():
    def identity(subscription, name):
        return arm(subscription, "apps", "Microsoft.Insights/components", name)

    return [
        _component(identity(SUB_1, "full"), SUB_1, {
            "business_service": "Payroll", "environment": "prod",
            "subscription_connection": "conn-a",
        }),
        _component(identity(SUB_1, "untagged"), SUB_1, {}),
        _component(identity(SUB_2, "other-sub"), SUB_2, {
            "business_service": "Payroll", "environment": "dev",
        }),
        _component(identity(SUB_1, "alias-case"), SUB_1, {
            "businessService": "Payroll", "Environment": "prod", "env": "prod",
        }),
    ]


COMPONENT_OUTCOMES = {
    "unrestricted": {"alias-case", "full", "other-sub", "untagged"},
    "business-service": {"alias-case", "full", "other-sub"},
    "environment-prod": {"full"},
    "connection-a": {"full"},
    "connection-demo": set(),
    "subscription-1": {"alias-case", "full", "untagged"},
    "subscription-1-business-service": {"alias-case", "full"},
    "subscription-1-environment-prod": {"full"},
    "owner": set(),
}
COMPONENT_SCOPES = {
    "unrestricted": {},
    "business-service": {"business_service": ["payroll"]},
    "environment-prod": {"environment": ["prod"]},
    "connection-a": {"subscription_connection": ["conn-a"]},
    "connection-demo": {"subscription_connection": ["demo"]},
    "subscription-1": {"subscription": [SUB_1]},
    "subscription-1-business-service": {"subscription": [SUB_1], "business_service": ["payroll"]},
    "subscription-1-environment-prod": {"subscription": [SUB_1], "environment": ["prod"]},
    "owner": {"owner": ["finance"]},
}


@pytest.mark.parametrize("name", COMPONENT_OUTCOMES)
def test_service_reliability_components_attribute_by_tags_unlike_inventory(name):
    rows = authorized_components(component_observations(), Scope.from_mapping(COMPONENT_SCOPES[name]))
    assert {row["resource_name"] for row in rows} == COMPONENT_OUTCOMES[name]


def test_component_attribution_is_exact_case_tag_keys_and_native_subscription():
    rows = authorized_components(component_observations(), Scope.from_mapping({}))
    by_name = {row["resource_name"]: row for row in rows}
    assert by_name["full"]["business_service"] == "payroll"
    assert by_name["full"]["subscription_connection"] == "conn-a"
    assert by_name["untagged"]["business_service"] == ""
    # `businessService` is an accepted alias; `Environment` and `env` are not environment keys.
    assert by_name["alias-case"]["business_service"] == "payroll"
    assert by_name["full"]["subscription_id"] == SUB_1
    forged = _component(
        arm(SUB_1, "apps", "Microsoft.Insights/components", "forged"), SUB_1,
        {"subscription": SUB_2, "business_service": "Payroll"},
    )
    only_sub_2 = authorized_components([forged], Scope.from_mapping({"subscription": [SUB_2]}))
    assert only_sub_2 == []


def test_business_service_scope_empties_inventory_but_finds_tagged_components(estate):
    scope = scope_for("business-service")
    assert observe(estate.local, estate.legacy, scope)["resources"] == []
    assert len(authorized_components(component_observations(), scope)) == 3
