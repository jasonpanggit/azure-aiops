"""SQL serving never touches the in-memory ``InventoryService``.

The service stays as the reference a generation is reconciled against, but a response
is built from the published generation (pointer, manifest, status sidecars, SQL rows),
the live operator catalog and the mapping repository alone. These tests arm a guard
that fails the moment any attribute of any ``InventoryService`` is read, after the
reference answers have been captured and the generation has been reconciled, and then
compare every route, in every scope, with the answers the service gave.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from inventory_scope_routes import ROUTES, build_client, call, shape
from inventory_scope_scenario import (
    OS_KEY,
    PAAS_KEY,
    SCOPE_NAMES,
    SCOPES,
    SOFTWARE_KEY,
    UBUNTU_KEY,
    VM_PROD,
    estate,
    scope_for,
)
from inventory_served_parity import routed_port, without_row_evidence
from inventory_unicode_scenario import (
    OS_KEYS,
    PAAS_KEYS,
    RESOURCE_IDS,
    SOFTWARE_KEYS,
    build_unicode_readers,
)
from inventory_unicode_scenario import SCOPES as UNICODE_SCOPES
from inventory_unicode_scenario import scope_for as unicode_scope_for
from test_inventory_product_read_foundation import product

from intelligence.inventory.generation_reconcile import InventoryReconciliationError
from intelligence.inventory.product_reader import inventory_product_provider
from intelligence.inventory.service import InventoryService

__all__ = ["estate", "product"]

TRANSPORT = {"product_generation_id", "source_engine", "source_table"}


@pytest.fixture
def guard(monkeypatch):
    """Arm to make any read of an ``InventoryService`` attribute fail the test."""
    state = {"armed": False}
    original = InventoryService.__getattribute__

    def guarded(self, name):
        if state["armed"]:
            raise AssertionError(f"InventoryService.{name} was read while serving")
        return original(self, name)

    monkeypatch.setattr(InventoryService, "__getattribute__", guarded)
    return state


def _methods(port, scope):
    """Every port response for one scope, as plain data."""
    out = {}
    for label, family in (("all", None), ("os", "os"), ("paas", "paas"), ("software", "software")):
        options = {"family": family} if family else {}
        out[f"resources-{label}"] = port.list_resources(scope, limit=50, **options)
    out["resources-filtered"] = port.list_resources(scope, query="vm", limit=50)
    out["asset"] = port.resolve_asset(scope, VM_PROD)
    out["os-collection"] = port.os_collection(scope, offset=0, limit=50)
    out["os-filtered"] = port.os_collection(
        scope, offset=0, limit=50, query="windows", filters={"lifecycle": "supported"}
    )
    for key in (OS_KEY, UBUNTU_KEY, "Nope|0"):
        out[f"os-detail-{key}"] = port.os_detail(key, scope, offset=0, limit=2)
        out[f"os-lifecycle-{key}"] = port.os_lifecycle_review(key, scope)
        out[f"os-group-{key}"] = port.os_lifecycle_group(key, scope)
    out["paas-collection"] = port.paas_collection(scope, offset=0, limit=50)
    out["paas-detail"] = port.paas_detail(PAAS_KEY, scope, offset=0, limit=1)
    name, version = SOFTWARE_KEY.split("|")
    out["software-detail"] = port.software_detail(name, version, scope, offset=0, limit=1)
    out["software-collection"] = port.software_collection(scope, offset=0, limit=50)
    out["narrative"] = port.narrative(scope)
    out["export"] = port.export_rows(scope)
    out["all-resources"] = port.list_all_resources(scope)
    out["containment"] = port.list_containment(scope)
    out["components"] = port.list_components(scope)
    out["evidence-time"] = port.evidence_observed_at(scope)
    return out


def _plain(value):
    """Responses without transport markers, citations (served per generation) or row evidence."""
    if hasattr(value, "__dataclass_fields__"):
        value = {name: getattr(value, name) for name in value.__dataclass_fields__}
    if isinstance(value, dict):
        return {
            key: _plain(item) for key, item in without_row_evidence(value).items()
            if key not in TRANSPORT and key != "evidence"
        }
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


@pytest.mark.parametrize("name", SCOPE_NAMES)
def test_every_port_response_is_identical_without_the_in_memory_service(estate, guard, name):
    scope = scope_for(name)
    expected = _methods(estate.local, scope)
    estate.provider()  # reconcile: the only step allowed to use the reference
    port = routed_port(estate)  # wired from the catalog and mappings, never the service
    estate.sql.calls.clear()
    guard["armed"] = True
    try:
        actual = _methods(port, scope)
    finally:
        guard["armed"] = False
    assert actual.keys() == expected.keys()
    for label in expected:
        assert _plain(actual[label]) == _plain(expected[label]), (name, label)


@pytest.mark.parametrize("name", list(SCOPES))
def test_every_route_answers_without_the_in_memory_service(estate, guard, tmp_path, name):
    dimensions = SCOPES[name]
    memory_client = build_client(
        estate, estate.local, export_root=tmp_path / "memory",
        mapping_repository=estate.legacy.mapping_repository,
    )
    expected = {route: shape(route, call(memory_client, route, dimensions)) for route in ROUTES}
    estate.provider()

    def forbidden():
        raise AssertionError("the in-memory inventory provider was resolved")

    client = build_client(
        estate, routed_port(estate), export_root=tmp_path / "routed", provider=forbidden,
        mapping_repository=estate.legacy.mapping_repository,
    )
    guard["armed"] = True
    try:
        actual = {route: shape(route, call(client, route, dimensions)) for route in ROUTES}
    finally:
        guard["armed"] = False
    assert actual == expected


def test_response_metadata_equals_the_services_and_derives_from_the_pointer(estate):
    served = estate.provider()
    service = estate.legacy
    generation = served.generation
    assert generation.generation_id == service.generation_id == "source-run"
    assert generation.observed_at == service.observed_at
    assert generation.query_version == service.query_version
    assert generation.product_generation_id == estate.product.generation
    assert generation.family_availability() == service.family_availability()
    scope = scope_for("sub-a")
    page = served.list_resources(scope, limit=1)
    assert (page["generation_id"], page["observed_at"], page["query_version"]) == (
        service.generation_id, service.observed_at, service.query_version
    )
    assert page["scope_qualification"] == service.scope_qualification(scope)
    assert page["warnings"] == service.resources(scope)["warnings"]
    for statuses in (service.source_status(), service.source_status_for_counts({})):
        assert generation.os_source_status(
            {k: v["row_count"] for k, v in statuses.items()}
        ) == statuses


def test_the_serving_objects_hold_no_reference_to_an_in_memory_service(estate):
    served = estate.provider()
    routed = routed_port(estate)
    assert not hasattr(served, "source") and not hasattr(routed, "local")
    for owner in (served, routed, served.generation):
        assert not any(isinstance(value, InventoryService) for value in vars(owner).values())


def test_a_served_projection_that_differs_from_the_reference_fails_reconciliation(estate):
    # Classifying lifecycle at another instant changes group details: it must not serve.
    provider = inventory_product_provider(
        provider_authority(estate), estate.sql, source_root=estate.source_root,
        eol_review=estate.legacy.eol_review, mapping_repository=estate.legacy.mapping_repository,
        now=lambda: datetime(2040, 1, 1, tzinfo=UTC),
    )
    with pytest.raises(InventoryReconciliationError):
        provider()


def provider_authority(estate):
    from intelligence.inventory.product_authority import InventoryProductAuthority

    return InventoryProductAuthority(estate.product.root)


@pytest.mark.parametrize("name", list(UNICODE_SCOPES))
def test_non_ascii_estate_is_served_without_the_in_memory_service(product, tmp_path, guard, name):
    uni = build_unicode_readers(product, tmp_path)
    scope = unicode_scope_for(name)

    def methods(port):
        out = {
            "list": port.list_resources(scope, limit=50),
            "text": port.list_resources(scope, query="café", limit=50),
            "os": port.os_collection(scope, offset=0, limit=50, query="™", filters={}),
            "paas": port.paas_collection(scope, offset=0, limit=50, query="É", filters={}),
            "narrative": port.narrative(scope), "export": port.export_rows(scope),
            "containment": port.list_containment(scope),
        }
        for key in OS_KEYS:
            out[f"os-{key}"] = port.os_detail(key, scope, offset=0, limit=5)
        for key in PAAS_KEYS:
            out[f"paas-{key}"] = port.paas_detail(key, scope, offset=0, limit=5)
        for software, version in SOFTWARE_KEYS:
            out[f"sw-{software}"] = port.software_detail(software, version, scope, offset=0, limit=5)
        for resource_id in RESOURCE_IDS:
            out[f"asset-{resource_id}"] = port.resolve_asset(scope, resource_id)
        return out

    expected = methods(uni.local)
    uni.provider()
    port = routed_port(uni)
    guard["armed"] = True
    try:
        actual = methods(port)
    finally:
        guard["armed"] = False
    for label in expected:
        assert _plain(actual[label]) == _plain(expected[label]), (name, label)
