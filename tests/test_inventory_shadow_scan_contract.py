"""Shadow parity across the distinct scan and serving projections."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_inventory_identity_payload_scan import _os, _provider
from test_inventory_product_query_new import SqliteInventoryReader

from api.scope import Scope
from intelligence.inventory.local_query_adapter import BoundedLocalInventoryQueryAdapter
from intelligence.inventory.normalization import normalize_paas_resources
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    compare_inventory_readers,
)
from intelligence.inventory.service import InventoryService


def _readers(*, extra_vms=0):
    vm = _provider("microsoft.compute/virtualmachines", "vm")
    arc = _provider("microsoft.hybridcompute/machines", "arc")
    app = _provider("microsoft.web/sites", "app")
    app["tags"] = app["properties"] = None
    extra = [_provider("microsoft.compute/virtualmachines", f"a{i}") for i in range(extra_vms)]
    resource_rows = normalize_paas_resources([vm, arc, app, *extra], "2026-01-01", run_id="run")
    os_rows = [_os(vm), _os(arc), *(_os(row) for row in extra)]
    os_rows[1]["machine_name"] = "machine-os-name"
    service = InventoryService({
        "generation_id": "source-1",
        "observations": os_rows,
        "resource_observations": resource_rows,
    })
    service._verified_source_snapshot = service.snapshot
    local = BoundedLocalInventoryQueryAdapter(service, max_rows=30)
    reader = SqliteInventoryReader()
    for row in os_rows:
        reader.insert("inventory/os_observations", product_generation_id="product-1",
                      **{k: v for k, v in row.items() if k != "evidence"})
    for row in resource_rows:
        reader.insert("inventory/resource_observations", product_generation_id="product-1", **row)

    class Visibility:
        def __call__(self, generation):
            return generation == "product-1"

        def manifest_for(self, generation):
            return SimpleNamespace(product_generation_id=generation, source_generation="source-1")

    sql = FabricSqlInventoryQueryAdapter(
        reader=reader,
        active_generation_provider=lambda: "product-1",
        family_availability_provider=lambda scope, _: service.family_availability(scope=scope),
        sql_generation_visibility_verifier=Visibility(),
    )
    return local, sql, reader, vm


def test_same_source_vm_and_arc_scan_match_serving_projections():
    local, sql, _, vm = _readers()
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    page = sql.list_resources(scope)
    scan = next(iter(sql.scan_resources(scope)))
    assert "properties" not in next(row for row in page.resources if row["resource_id"] == vm["id"])
    assert next(row for row in scan.resources if row["resource_id"] == vm["id"])["properties"] == vm["properties"]
    assert compare_inventory_readers(local, sql, scope, lookup_ids=(vm["id"],)).reasons == ()


def test_shadow_detects_wrong_serving_page_and_lookup_despite_matching_scans():
    local, sql, reader, vm = _readers()
    table = reader.contracts["inventory/os_observations"].table_name
    reader.connection.execute(
        f'UPDATE dbo."{table}" SET machine_name = ? WHERE resource_id = ?',
        ("wrong-name", vm["id"]),
    )
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    report = compare_inventory_readers(local, sql, scope, lookup_ids=(vm["id"],))
    assert "page" in report.reasons
    assert "lookup" in report.reasons


@pytest.mark.parametrize("operation", ["page", "lookup"])
def test_identical_bad_serving_responses_still_fail(operation):
    local, _, _, vm = _readers()

    class BrokenReader:
        def __init__(self):
            self.delegate = local.pin_generation()

        def __getattr__(self, name):
            return getattr(self.delegate, name)

        def pin_generation(self):
            return self

        def list_resources(self, *args, **kwargs):
            page = self.delegate.list_resources(*args, **kwargs)
            if operation == "page":
                rows = [dict(row) for row in page.resources]
                rows[0]["resource_group"] = "wrong-group"
                return replace(page, resources=rows)
            return page

        def get_resource(self, scope, resource_id):
            row = self.delegate.get_resource(scope, resource_id)
            if operation == "lookup" and row is not None:
                return {**row, "resource_group": "wrong-group"}
            return row

    reader = BrokenReader()
    report = compare_inventory_readers(
        reader, reader, Scope.from_mapping({"subscription": ["sub-a"]}),
        lookup_ids=(vm["id"],),
    )
    assert operation in report.reasons


def test_identical_bad_lookup_beyond_first_page_is_checked_against_list():
    local, _, _, vm = _readers(extra_vms=6)

    class BrokenLookup:
        def __init__(self):
            self.delegate = local.pin_generation()

        def __getattr__(self, name):
            return getattr(self.delegate, name)

        def pin_generation(self):
            return self

        def get_resource(self, scope, resource_id):
            row = self.delegate.get_resource(scope, resource_id)
            if row is not None and resource_id == vm["id"]:
                return {**row, "environment": "incorrect"}
            return row

    reader = BrokenLookup()
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    assert vm["id"] not in [row["resource_id"] for row in reader.list_resources(scope, limit=5).resources]
    assert "lookup" in compare_inventory_readers(reader, reader, scope, lookup_ids=(vm["id"],)).reasons
