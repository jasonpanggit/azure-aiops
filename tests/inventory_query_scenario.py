"""Deterministic inventory rows for query-scale contracts."""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from typing import Any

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
