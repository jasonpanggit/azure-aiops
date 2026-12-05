"""build_inventory_sql_adapter must construct against the real adapter classes.

Domain refresh tests mock the builder, which let a constructor-signature
mismatch reach production; this exercises the real wiring with fake I/O.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from intelligence.inventory import product_reader
from intelligence.inventory.query_adapter import InventoryQueryUnavailableError


class _Verifier:
    def __init__(self, *, reader, publisher=None, authority=None) -> None:
        self.visible = True

    def __call__(self, generation: str) -> bool:
        return self.visible

    def manifest_for(self, generation: str):
        return SimpleNamespace(
            product_generation_id=generation, source_generation="source-run-1"
        )


def _publisher(tmp_path, generation="product-1"):
    pointer = SimpleNamespace(active_generation=generation)
    return SimpleNamespace(
        read_pointer=lambda: SimpleNamespace(pointer=pointer), product_root=tmp_path
    )


@pytest.fixture
def raw_reader():
    return SimpleNamespace(endpoint=SimpleNamespace(schema="dbo"), query=lambda *a, **k: [])


def test_builder_wires_a_pinned_scan_adapter(monkeypatch, tmp_path, raw_reader):
    monkeypatch.setattr(product_reader, "FabricSqlInventoryGenerationVerifier", _Verifier)

    adapter = product_reader.build_inventory_sql_adapter(
        _publisher(tmp_path), raw_reader, expected_generation="product-1"
    )

    assert adapter is not None
    assert adapter.source_generation() == "source-run-1"


def test_builder_rejects_a_moved_product_pointer(monkeypatch, tmp_path, raw_reader):
    monkeypatch.setattr(product_reader, "FabricSqlInventoryGenerationVerifier", _Verifier)
    with pytest.raises(InventoryQueryUnavailableError, match="changed"):
        product_reader.build_inventory_sql_adapter(
            _publisher(tmp_path, "product-2"), raw_reader, expected_generation="product-1"
        )


def test_builder_requires_the_sql_endpoint(monkeypatch, tmp_path):
    monkeypatch.setattr(product_reader, "FabricSqlInventoryGenerationVerifier", _Verifier)
    with pytest.raises(InventoryQueryUnavailableError, match="SQL endpoint"):
        product_reader.build_inventory_sql_adapter(_publisher(tmp_path), None)
