from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from api.scope import Scope
from intelligence.inventory import fabric_contracts
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
    InventoryShadowReport,
)
from intelligence.inventory.rollout import (
    _SHADOW_ADMISSION,
    InventoryReaderSelector,
    InventoryReaderStage,
    StagedInventoryReadPort,
    select_inventory_reader,
)
from intelligence.inventory.service import InventoryService


class _Port:
    def __init__(self, value):
        self.value = value

    def list_resources(self, scope, **kwargs):
        return {"reader": self.value, "scope": scope.to_dict(), "options": kwargs}

    def get_resource(self, scope, resource_id):
        return {"reader": self.value, "resource_id": resource_id}

    def scan_resources(self, scope, *, batch_size=500):
        return iter((self.value,))

    def list_containment(self, scope):
        return [{"reader": self.value}]


class _SoftwarePort:
    def __init__(self, service, reader):
        self.service = service
        self.reader = reader
        self.calls = 0

    def software_collection(self, scope, *, offset=0, limit=100):
        self.calls += 1
        return {
            "data": {
                "groups": [{"name": "example"}],
                "source_status": [],
                "query_version": "v1",
                "observed_at": "2026-12-03T00:00:00Z",
                "generation_id": "generation-1",
                "requested_scope": scope.to_dict(),
            },
            "total": 1,
            "evidence": {"reader": self.reader},
            "warnings": [],
        }


class _LegacyReadPort:
    def __init__(self, service, *, product_metadata_provider=None):
        self.service = service
        self.product_metadata_provider = product_metadata_provider


def _scope(*subscriptions):
    return Scope.from_mapping({"subscription": subscriptions})


def test_canary_is_server_scoped_and_requires_a_matching_comparison():
    local, product = _Port("local"), _Port("product")
    calls = []

    def compare(scope):
        calls.append(scope.to_dict())
        return product, InventoryShadowReport(())

    staged = StagedInventoryReadPort(
        InventoryReaderSelector(InventoryReaderStage.CANARY, frozenset({"sub-a"})),
        local,
        compare,
        lambda: pytest.fail("unexpected unavailable comparison"),
    )
    assert staged.list_resources(_scope("sub-a"), limit=1)["reader"] == "product"
    assert staged.get_resource(_scope("sub-a"), "vm")["reader"] == "product"
    assert list(staged.scan_resources(_scope("sub-a"))) == ["product"]
    assert staged.list_containment(_scope("sub-a")) == [{"reader": "product"}]
    assert staged.list_resources(_scope("sub-a", "sub-b"))["reader"] == "local"
    assert staged.list_resources(Scope.unrestricted())["reader"] == "local"
    assert staged.list_resources(_scope("sub-a").with_dimension("region", "west"))["reader"] == "product"
    assert len(calls) == 5

    blocked = StagedInventoryReadPort(
        staged.selector, local, lambda _: (product, InventoryShadowReport(("count",))), lambda: None
    )
    with pytest.raises(InventoryQueryUnavailableError, match="canary"):
        blocked.list_resources(_scope("sub-a"))


def test_shadow_returns_local_without_waiting_and_limits_concurrent_comparisons():
    local = _Port("local")
    entered, finish = threading.Event(), threading.Event()
    unavailable = []

    def compare(scope):
        entered.set()
        assert finish.wait(5)
        return _Port("product"), InventoryShadowReport(())

    staged = StagedInventoryReadPort(
        InventoryReaderSelector(InventoryReaderStage.SHADOW),
        local,
        compare,
        lambda: unavailable.append(True),
    )
    try:
        assert staged.list_resources(_scope("sub-a"))["reader"] == "local"
        assert entered.wait(5)
        assert staged.list_resources(_scope("sub-a"))["reader"] == "local"
        assert unavailable == [True]
    finally:
        finish.set()
        assert _SHADOW_ADMISSION.acquire(timeout=5)
        _SHADOW_ADMISSION.release()


def test_shadow_failure_is_reported_without_affecting_the_local_response():
    local = _Port("local")
    reported = threading.Event()

    def compare(scope):
        raise RuntimeError("private upstream error")

    staged = StagedInventoryReadPort(
        InventoryReaderSelector(InventoryReaderStage.SHADOW),
        local,
        compare,
        reported.set,
    )
    assert staged.list_resources(_scope("sub-a"))["reader"] == "local"
    assert reported.wait(5)
    assert _SHADOW_ADMISSION.acquire(timeout=5)
    _SHADOW_ADMISSION.release()


def test_default_on_cannot_silently_select_local():
    with pytest.raises(InventoryQueryUnavailableError, match="product"):
        select_inventory_reader(
            InventoryReaderSelector(InventoryReaderStage.DEFAULT_ON),
            _scope("sub-a"),
            _Port("local"),
            lambda _: (None, InventoryShadowReport(("unavailable",))),
            lambda: None,
        )


@pytest.mark.parametrize("visible_mappings", [False, True])
def test_software_canary_supports_legacy_mapping_collection_api(visible_mappings):
    service = object.__new__(InventoryService)
    service.has_visible_software_mappings = None
    service.mapping_collection = lambda scope, *, offset, limit: {
        "total": int(visible_mappings)
    }
    local = _SoftwarePort(service, "local")
    product = _SoftwarePort(None, "product")
    comparisons = []

    def compare(scope):
        comparisons.append(scope.to_dict())
        return product, InventoryShadowReport(())

    staged = StagedInventoryReadPort(
        InventoryReaderSelector(InventoryReaderStage.CANARY, frozenset({"sub-a"})),
        local,
        compare,
        lambda: pytest.fail("unexpected unavailable comparison"),
    )

    result = staged.software_collection(_scope("sub-a"), limit=1)

    if visible_mappings:
        assert result["evidence"]["reader"] == "local"
        assert local.calls == 1
        assert product.calls == 0
        assert comparisons == []
    else:
        assert local.calls == 1
        assert product.calls == 1
        assert comparisons == [{"subscription": ["sub-a"]}]


@pytest.mark.parametrize("visible_mappings", [False, True])
def test_software_canary_adapts_legacy_read_port_and_sql_reader(
    visible_mappings, monkeypatch
):
    legacy_service = object.__new__(InventoryService)
    legacy_service.has_visible_software_mappings = None
    mapping_calls = []
    legacy_calls = []
    expected_data = {
        "groups": [{"name": "example"}],
        "source_status": {},
        "query_version": "v1",
        "observed_at": "observed",
        "generation_id": "generation-1",
        "requested_scope": _scope("sub-a").to_dict(),
    }
    legacy_service.mapping_collection = lambda scope, *, offset, limit: (
        mapping_calls.append((offset, limit)) or {"total": int(visible_mappings)}
    )
    legacy_service.software_collection = lambda scope, *, offset, limit: (
        legacy_calls.append((offset, limit))
        or {
            "data": expected_data,
            "total": 1,
            "evidence": [{"source": "legacy"}],
            "warnings": [],
        }
    )
    local = _LegacyReadPort(legacy_service)

    pinned_reader = SimpleNamespace(
        list_software_groups=lambda scope, *, offset, limit: SimpleNamespace(
            groups=expected_data["groups"],
            total=1,
            generation_id="generation-1",
            observation_count=1,
        ),
        source_generation=lambda: "generation-1",
        software_source_status=lambda scope, generation, count: {},
    )
    sql_service = object.__new__(FabricSqlInventoryQueryAdapter)
    sql_calls = []
    sql_service.pin_generation = lambda: sql_calls.append(True) or pinned_reader
    product = _LegacyReadPort(
        sql_service, product_metadata_provider=lambda generation: ("v1", "observed")
    )
    monkeypatch.setattr(
        fabric_contracts,
        "generation_qualified_inventory_contracts",
        lambda: {
            "inventory/software_observations": SimpleNamespace(
                table_name="software_observations"
            )
        },
    )
    comparisons = []

    staged = StagedInventoryReadPort(
        InventoryReaderSelector(InventoryReaderStage.CANARY, frozenset({"sub-a"})),
        local,
        lambda scope: (
            comparisons.append(scope.to_dict()) or (product, InventoryShadowReport(()))
        ),
        lambda: pytest.fail("unexpected unavailable comparison"),
    )

    result = staged.software_collection(_scope("sub-a"), limit=1)

    assert mapping_calls == [(0, 1)]
    assert legacy_calls == [(0, 1)]
    assert result["total"] == 1
    assert result["data"] == expected_data
    if visible_mappings:
        assert result["source_engine"] == "intelligence.inventory.InventoryService"
        assert sql_calls == []
        assert comparisons == []
    else:
        assert result["source_engine"] == "intelligence.inventory.FabricSqlInventoryQueryAdapter"
        assert result["source_table"] == "software_observations"
        assert result["evidence"] == [{"source": "legacy"}]
        assert sql_calls == [True]
        assert comparisons == [{"subscription": ["sub-a"]}]
