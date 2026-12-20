"""Focused tests for canonical product payload integrity."""

import pyarrow as pa
import pytest

from fabric.product_manifest import ProductTable, schema_hash


def test_product_table_freezes_canonical_rows_and_keeps_duplicates():
    schema = pa.schema([pa.field("name", pa.string()), pa.field("count", pa.int64())])
    rows = [{"name": "b", "count": 2}, {"name": "a", "count": 1}]
    first = ProductTable.from_rows(
        logical_name="inventory/example",
        physical_name="inventory_example_product",
        schema=schema,
        rows=rows,
    )
    second = ProductTable.from_rows(
        logical_name="inventory/example",
        physical_name="inventory_example_product",
        schema=schema,
        rows=list(reversed(rows)),
    )
    rows[0]["name"] = "changed"
    exposed = first.rows()
    exposed[0]["name"] = "also changed"
    assert first.rows() == second.rows()
    assert first.content_hash == second.content_hash

    duplicated = ProductTable.from_rows(
        logical_name="inventory/example",
        physical_name="inventory_example_product",
        schema=schema,
        rows=second.rows() + second.rows()[:1],
    )
    assert duplicated.content_hash != first.content_hash


def test_product_table_rejects_noncanonical_values():
    schema = pa.schema([pa.field("value", pa.float64())])
    with pytest.raises(ValueError, match="JSON"):
        ProductTable.from_rows(
            logical_name="inventory/example",
            physical_name="inventory_example_product",
            schema=schema,
            rows=[{"value": float("nan")}],
        )


def test_product_table_rejects_data_that_cannot_match_physical_schema():
    schema = pa.schema([pa.field("name", pa.string(), nullable=False)])
    for row in ({"name": None}, {"name": "valid", "unexpected": "value"}):
        with pytest.raises(ValueError):
            ProductTable.from_rows(
                logical_name="inventory/example",
                physical_name="inventory_example_product",
                schema=schema,
                rows=[row],
            )


def test_schema_digest_covers_nullability():
    optional = pa.schema([pa.field("name", pa.string())])
    required = pa.schema([pa.field("name", pa.string(), nullable=False)])
    assert schema_hash(optional) != schema_hash(required)


def test_schema_digest_normalizes_delta_list_elements_without_dropping_metadata():
    item = pa.schema([pa.field("values", pa.list_(pa.field("item", pa.string())))])
    element = pa.schema([pa.field("values", pa.list_(pa.field("element", pa.string())))])
    assert schema_hash(item) == schema_hash(element)
    altered = pa.schema([pa.field("values", pa.list_(pa.field("element", pa.string(), False)))])
    assert schema_hash(item) != schema_hash(altered)
    with pytest.raises(ValueError, match="schema-level metadata"):
        schema_hash(item.with_metadata({b"owner": b"inventory"}))
