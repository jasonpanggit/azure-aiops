"""Deterministic inventory rows for query-scale contracts."""

from __future__ import annotations

import re
import sqlite3
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from intelligence.inventory.fabric_contracts import (
    generation_qualified_inventory_contracts,
)
from intelligence.inventory.models import resource_payload_hash


def inventory_query_rows() -> list[dict[str, Any]]:
    """Return 25,001 unique rows across two tenants, subscriptions and families."""
    rows = []
    for sequence in range(25_001):
        index = (sequence * 7_919) % 25_001
        subscription = "sub-a" if index < 20_001 else "sub-b"
        tenant = "tenant-a" if subscription == "sub-a" else "tenant-b"
        family = "os" if index % 2 == 0 else "paas"
        resource_type = (
            "microsoft.compute/virtualmachines"
            if family == "os"
            else "microsoft.web/sites"
        )
        resource_group = "rg-late" if index == 19_999 else f"rg-{index % 7}"
        resource_id = (
            f"/subscriptions/{subscription}/resourceGroups/{resource_group}"
            f"/providers/{resource_type}/resource-{index:05d}"
        )
        rows.append(
            {
                "tenant_id": tenant,
                "subscription_id": subscription,
                "resource_id": resource_id,
                "resource_name": f"name-{index % 97:02d}",
                "resource_type": resource_type,
                "resource_group": resource_group,
                "location": "australiaeast",
                "family": family,
                "observed_at": "2026-01-01T00:00:00Z",
                "ingestion_run_id": "source-generation-1",
                "source_type": "arg",
                "source_table": "Resources",
                "query_version": "resource-observation-v1",
                "provider_payload_json": "{}",
                "tags_json": "{}",
                "provenance_json": "{}",
            }
        )
    return rows


def inventory_service_payload(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Split the expected resource projection into its real source datasets."""
    return {
        "observations": [
            {
                **row,
                "machine_name": row["resource_name"],
                "source_type": "azure_vm",
                "source_status": "ready",
                "evidence": [],
            }
            for row in rows
            if row["family"] == "os"
        ],
        "resource_observations": [row for row in rows if row["family"] == "paas"],
    }


@dataclass(frozen=True)
class SqlCall:
    """A query and its transport limit recorded by the test reader."""

    sql: str
    parameters: tuple[Any, ...]
    max_rows: int | None


class ScriptedInventorySqlReader:
    """Return scripted SQL results while recording transport and bindings."""

    def __init__(self, results: list[list[dict[str, Any]]]) -> None:
        self.results = deque(results)
        self.calls: list[SqlCall] = []

    def query(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
        *,
        max_rows: int | None = None,
    ) -> list[dict[str, Any]]:
        self.calls.append(SqlCall(sql, tuple(parameters), max_rows))
        if not self.results:
            raise AssertionError("Unexpected inventory SQL query")
        rows = self.results.popleft()
        if max_rows is None or len(rows) > max_rows:
            raise AssertionError("Inventory SQL query exceeded its transport limit")
        return [_sql_row(row) for row in rows]


class DeterministicScanReader:
    """Return bounded batches only when SQL advances the scan position."""

    def __init__(
        self,
        rows: list[dict[str, Any]],
        *,
        generation: str,
        subscription: str,
        batch_size: int,
    ) -> None:
        self.rows = rows
        self.generation = generation
        self.subscription = subscription
        self.batch_size = batch_size
        self.offset = 0
        self.calls: list[SqlCall] = []
        self.page_queries: set[tuple[str, tuple[Any, ...]]] = set()

    def query(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
        *,
        max_rows: int | None = None,
    ) -> list[dict[str, Any]]:
        parameters = tuple(parameters)
        self.calls.append(SqlCall(sql, parameters, max_rows))
        assert self.generation in parameters and self.subscription in parameters
        assert max_rows is not None
        if "count" in sql.casefold():
            assert max_rows == 1
            return [{"total_count": len(self.rows)}]
        assert max_rows <= self.batch_size + 1
        signature = (sql, parameters)
        assert signature not in self.page_queries, "scan repeated a page query"
        self.page_queries.add(signature)
        assert len(self.page_queries) <= (len(self.rows) // self.batch_size) + 2
        offset_match = re.search(r"\boffset\s+(\?|\d+)\s+rows\b", sql, re.IGNORECASE)
        if offset_match:
            token = offset_match.group(1)
            offset = (
                parameters[sql[: offset_match.start(1)].count("?")]
                if token == "?"
                else int(token)
            )
            assert offset == self.offset
        elif self.offset:
            assert self.rows[self.offset - 1]["resource_id"] in parameters
        result = [_sql_row(row) for row in self.rows[self.offset : self.offset + max_rows]]
        self.offset += min(self.batch_size, len(result))
        return result


def _sql_row(row: dict[str, Any]) -> dict[str, Any]:
    result = dict(row)
    if "tags_json" in row and "provider_payload_json" in row:
        result.setdefault(
            "resource_payload_hash",
            resource_payload_hash(row["tags_json"], row["provider_payload_json"]),
        )
    return result


class SqliteInventorySqlReader:
    """Execute the adapter's real SQL over generation-tagged product tables.

    Every row of every generation is loaded, so a query that drops its
    generation or scope predicate returns visibly foreign rows. Each call is
    recorded with its transport limit.
    """

    def __init__(
        self,
        generations: Mapping[str, list[dict[str, Any]]],
        *,
        os_table: bool = True,
    ) -> None:
        # SQLite cannot index the scan's correlated OS-dedup lookup, so
        # estate-scale scans load OS identities from provider rows only.
        self.endpoint = SimpleNamespace(schema="dbo")
        self.connection = sqlite3.connect(":memory:", check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("ATTACH DATABASE ':memory:' AS dbo")
        self.connection.create_function(
            "ISNONASCII", 1,
            lambda value: int(value is not None and any(not " " <= c <= "~" for c in value)),
        )
        self.calls: list[SqlCall] = []
        self._ordered: dict[tuple[str, tuple[Any, ...]], list[dict[str, Any]]] = {}
        contracts = generation_qualified_inventory_contracts()
        self._create("inventory/os_observations", contracts)
        self._create("inventory/resource_observations", contracts)
        for generation, rows in generations.items():
            self._insert(
                "inventory/os_observations", contracts,
                (_os_table_row(row, generation) for row in rows if os_table and row["family"] == "os"),
            )
            self._insert(
                "inventory/resource_observations", contracts,
                (_resource_table_row(row, generation) for row in rows),
            )
        for table in ("os", "resource"):
            name = contracts[f"inventory/{table}_observations"].table_name
            for column in ("product_generation_id", "subscription_scope_key", "resource_id"):
                self.connection.execute(
                    f'CREATE INDEX dbo."ix_{name}_{column}" ON "{name}" ("{column}")'
                )

    def _create(self, logical: str, contracts: Mapping[str, Any]) -> None:
        contract = contracts[logical]
        columns = ", ".join(f'"{field.name}"' for field in contract.schema)
        self.connection.execute(f'CREATE TABLE dbo."{contract.table_name}" ({columns})')

    def _insert(self, logical: str, contracts: Mapping[str, Any], rows: Any) -> None:
        contract = contracts[logical]
        names = [field.name for field in contract.schema]
        self.connection.executemany(
            f'INSERT INTO dbo."{contract.table_name}" '
            f'({", ".join(chr(34) + name + chr(34) for name in names)}) '
            f'VALUES ({", ".join("?" for _ in names)})',
            ([row.get(name) for name in names] for row in rows),
        )

    def query(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
        *,
        max_rows: int | None = None,
    ) -> list[dict[str, Any]]:
        parameters = tuple(parameters)
        self.calls.append(SqlCall(sql, parameters, max_rows))
        assert max_rows is not None, "inventory SQL must declare a transport limit"
        translated = (
            sql.replace("COUNT_BIG(", "COUNT(")
            .replace("DATALENGTH(", "LENGTH(")
            .replace("COLLATE Latin1_General_100_BIN2_UTF8", "COLLATE BINARY")
        )
        translated = re.sub(
            r"(\[\w+\]) COLLATE BINARY LIKE '%\[\^ -~\]%'", r"ISNONASCII(\1)", translated
        )
        if "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY" in translated:
            # Page the ordered result in Python so a scan runs its ordering
            # once rather than once per batch; the SQL text is unchanged.
            ordered = translated.replace(" OFFSET ? ROWS FETCH NEXT ? ROWS ONLY", "")
            key = (ordered, parameters[:-2])
            if key not in self._ordered:
                self._ordered[key] = [
                    dict(row) for row in self.connection.execute(ordered, parameters[:-2])
                ]
            offset, fetch = parameters[-2:]
            rows = self._ordered[key][offset : offset + fetch]
            assert len(rows) <= max_rows, "Inventory SQL query exceeded its transport limit"
            return rows
        if "SELECT TOP (1) " in translated:
            translated = translated.replace("SELECT TOP (1) ", "SELECT ") + " LIMIT 1"
        rows = [dict(row) for row in self.connection.execute(translated, parameters)]
        assert len(rows) <= max_rows, "Inventory SQL query exceeded its transport limit"
        return rows


def _os_table_row(row: dict[str, Any], generation: str) -> dict[str, Any]:
    return {
        "product_generation_id": generation,
        "subscription_scope_key": row["subscription_id"],
        "resource_id": row["resource_id"],
        "machine_name": row["resource_name"],
        "source_type": row.get("os_source_type", "azure_vm"),
        "review_required": row.get("review_required", False),
        "subscription_id": row["subscription_id"],
        "resource_group": row["resource_group"],
        "environment": row.get("environment") or "Unknown",
        "os_name": row.get("os_name", "Windows Server"),
        "os_version": row.get("os_version", "2022"),
        "observed_at": row["observed_at"],
        "query_version": row["query_version"],
    }


def _resource_table_row(row: dict[str, Any], generation: str) -> dict[str, Any]:
    return {
        **row,
        "product_generation_id": generation,
        "subscription_scope_key": row["subscription_id"],
        "resource_payload_hash": resource_payload_hash(
            row["tags_json"], row["provider_payload_json"]
        ),
    }


def expected_order(rows: list[dict[str, Any]]) -> list[str]:
    """Return resource IDs in the adapter's contractual family/resource order."""
    return [row["resource_id"] for row in sorted(rows, key=lambda r: (r["family"], r["resource_id"]))]


def assert_same(actual: list[Any], expected: list[Any], what: str) -> None:
    """Compare estate-sized lists without rendering them in a failure report."""
    if actual != expected:
        first = next(
            (i for i, (a, b) in enumerate(zip(actual, expected, strict=False)) if a != b),
            min(len(actual), len(expected)),
        )
        raise AssertionError(
            f"{what}: first difference at index {first} "
            f"(actual {len(actual)} items, expected {len(expected)})"
        )
