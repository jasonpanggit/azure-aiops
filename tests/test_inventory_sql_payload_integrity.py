"""Offline regression tests for inventory SQL payload integrity."""

from __future__ import annotations

import pytest
from inventory_query_scenario import SqliteInventorySqlReader, inventory_query_rows

from api.scope import Scope
from intelligence.inventory.fabric_contracts import (
    generation_qualified_inventory_contracts,
)
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
)


@pytest.mark.parametrize("column", ["tags_json", "provider_payload_json"])
def test_tampered_valid_json_is_rejected_by_all_inventory_reads(column):
    row = next(row for row in inventory_query_rows() if row["family"] == "paas")
    reader = SqliteInventorySqlReader({"gen": [row]}, os_table=False)
    table = generation_qualified_inventory_contracts()["inventory/resource_observations"].table_name
    reader.connection.execute(
        f'UPDATE dbo."{table}" SET "{column}" = ? WHERE resource_id = ?',
        ('{"changed":true}', row["resource_id"]),
    )
    adapter = FabricSqlInventoryQueryAdapter(
        reader=reader,
        generation="gen",
        sql_generation_visibility_verifier=lambda _: True,
    )
    scope = Scope.from_mapping({"subscription": [row["subscription_id"]]})
    for read in (
        lambda: adapter.list_resources(scope),
        lambda: adapter.get_resource(scope, row["resource_id"]),
        lambda: list(adapter.scan_resources(scope)),
    ):
        with pytest.raises(InventoryQueryUnavailableError, match="payload integrity"):
            read()


@pytest.mark.parametrize("digest", [None, "", "not-a-digest"])
def test_missing_or_invalid_digest_is_rejected_even_for_null_payload(digest):
    row = next(row for row in inventory_query_rows() if row["family"] == "paas")
    reader = SqliteInventorySqlReader({"gen": [row]}, os_table=False)
    table = generation_qualified_inventory_contracts()["inventory/resource_observations"].table_name
    reader.connection.execute(
        f'UPDATE dbo."{table}" SET resource_payload_hash = ?, '
        "provider_payload_json = NULL, tags_json = NULL WHERE resource_id = ?",
        (digest, row["resource_id"]),
    )
    adapter = FabricSqlInventoryQueryAdapter(reader=reader, generation="gen")
    scope = Scope.from_mapping({"subscription": [row["subscription_id"]]})
    with pytest.raises(InventoryQueryUnavailableError, match="payload digest"):
        adapter.get_resource(scope, row["resource_id"])
