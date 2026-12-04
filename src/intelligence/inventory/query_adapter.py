"""Generation-pinned, scope-first SQL resource pages, adapted to main's projection."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from azure.core.exceptions import AzureError

from api.scope import Scope

from .fabric_contracts import generation_qualified_inventory_contracts
from .models import resource_payload_hash
from .payload_store import InventoryPayloadUnavailableError

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_COLLATION = "Latin1_General_100_BIN2_UTF8"
_OS_FIELDS = (
    "family", "resource_id", "resource_name", "resource_type", "subscription_id",
    "resource_group", "environment", "observed_at", "os_name", "os_version",
)
_RESOURCE_FIELDS = (
    "family", "resource_id", "resource_name", "resource_type", "tenant_id",
    "subscription_id", "resource_group", "location", "sku", "tier", "runtime",
    "provisioning_state", "os_name", "os_version", "observed_at", "query_version",
)
_SQL_FIELDS = (
    *_RESOURCE_FIELDS, "environment", "tags_json", "provider_payload_json",
    "ordering_source_type", "row_origin", "resource_payload_hash",
)
SOFTWARE_SQL_FIELDS = (
    "software_name", "software_version", "raw_software_name", "raw_software_version",
    "canonical_identity", "resource_id", "machine_name", "source_computer_id",
    "source_type", "join_status", "subscription_id", "resource_group", "environment",
    "publisher", "software_type", "observed_at", "mapping_id", "mapping_status",
    "mapping_revision", "mapping_method", "mapping_confidence", "mapping_source_timestamp",
)


class InventoryQueryUnavailableError(RuntimeError):
    """The selected inventory SQL page cannot be safely served."""


class InventorySqlReader:
    """Translate transport failures without hiding programming or scope errors."""

    def __init__(self, reader: Any) -> None:
        from fabric.sql_endpoint import FabricSqlQueryLimitError

        try:
            import pyodbc
        except ImportError:
            sql_errors: tuple[type[Exception], ...] = ()
        else:
            sql_errors = (pyodbc.Error,)
        self._errors = (AzureError, FabricSqlQueryLimitError, OSError) + sql_errors
        self._reader = reader
        self.endpoint = reader.endpoint

    def query(
        self, sql: str, parameters: tuple[Any, ...] = (), *, max_rows: int | None = None
    ) -> list[dict[str, Any]]:
        """Run one bounded SQL query; upstream errors remain explicit unavailability."""
        try:
            return self._reader.query(sql, parameters, max_rows=max_rows)
        except self._errors as exc:
            raise InventoryQueryUnavailableError("Inventory SQL query is unavailable") from exc

    def column_names(self, table: str) -> set[str]:
        """Read a relation schema or fail closed."""
        try:
            return self._reader.column_names(table)
        except self._errors as exc:
            raise InventoryQueryUnavailableError("Inventory SQL schema is unavailable") from exc


@dataclass(frozen=True)
class InventoryResourcePage:
    """An exact count and bounded page from one verified product generation."""

    resources: list[dict[str, Any]]
    total: int
    generation_id: str
    has_more: bool
    family_availability: Mapping[str, Any] | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class InventorySoftwarePage:
    """A bounded page of SQL software observations from one product generation."""

    observations: list[dict[str, Any]]
    total: int
    generation_id: str


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError("Invalid inventory SQL identifier")
    return f"[{value}]"


def _require_scope(scope: Scope) -> None:
    if not isinstance(scope, Scope):
        raise TypeError("Inventory queries require a server-derived Scope")
    if set(scope.dimensions) - {"subscription"}:
        raise InventoryQueryUnavailableError(
            "Inventory SQL cannot represent all requested scope dimensions"
        )


def _validate_page(offset: int, limit: int) -> None:
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a nonnegative integer")
    if type(limit) is not int or not 1 <= limit <= 10_000:
        raise ValueError("limit must be between 1 and 10000")


def _project(
    row: Mapping[str, Any], payload_provider: Callable[[str], tuple[str, str]]
) -> dict[str, Any]:
    if row["row_origin"] == "os":
        return {**{key: row.get(key) for key in _OS_FIELDS},
                "environment": str(row.get("environment") or "").strip() or "Unknown",
                "source_type": row["ordering_source_type"]}
    result = {key: row.get(key) for key in _RESOURCE_FIELDS}
    tags, payload, expected = (
        row.get("tags_json"), row.get("provider_payload_json"), row.get("resource_payload_hash")
    )
    if not isinstance(expected, str) or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
        raise InventoryQueryUnavailableError("Inventory SQL resource payload digest is invalid")
    try:
        actual = resource_payload_hash(tags, payload)
    except TypeError:
        actual = None
    if actual != expected:
        try:
            tags, payload = payload_provider(expected)
        except (InventoryPayloadUnavailableError, TypeError, ValueError) as exc:
            raise InventoryQueryUnavailableError("Inventory SQL payload recovery failed") from exc
        if resource_payload_hash(tags, payload) != expected:
            raise InventoryQueryUnavailableError("Inventory SQL payload integrity mismatch")
    try:
        for key, value in (("tags", tags), ("properties", payload)):
            decoded = json.loads(value)
            if decoded is not None and not isinstance(decoded, dict):
                raise ValueError("Resource payload must be an object")
            result[key] = decoded or {}
    except (TypeError, ValueError) as exc:
        raise InventoryQueryUnavailableError("Inventory SQL payload is invalid") from exc
    return result


class FabricSqlInventoryQueryAdapter:
    """Read the existing product with main's non-deduplicating observation semantics."""

    def __init__(
        self, *, reader: InventorySqlReader, generation: str,
        family_availability_provider: Callable[[Scope, str], Mapping[str, Any]],
        resource_payload_provider: Callable[[str], tuple[str, str]],
    ) -> None:
        if not isinstance(generation, str) or not generation.strip():
            raise InventoryQueryUnavailableError("No active inventory product generation")
        self._reader = reader
        self.generation = generation
        self._availability = family_availability_provider
        self._payload = resource_payload_provider

    def _base(self, scope: Scope) -> tuple[str, tuple[Any, ...]]:
        contracts = generation_qualified_inventory_contracts()
        schema = _identifier(self._reader.endpoint.schema or "dbo")
        os_table = _identifier(contracts["inventory/os_observations"].table_name)
        resource_table = _identifier(contracts["inventory/resource_observations"].table_name)
        parameters: list[Any] = []

        def predicates() -> str:
            parts = [f"[product_generation_id] COLLATE {_COLLATION} = ?"]
            parameters.append(self.generation)
            if not scope.is_satisfiable():
                parts.append("1 = 0")
            elif values := sorted(scope.values("subscription")):
                placeholders = ", ".join("?" for _ in values)
                parts.append(
                    f"[subscription_scope_key] COLLATE {_COLLATION} IN ({placeholders})"
                )
                parameters.extend(values)
            return " AND ".join(parts)

        os_where, resource_where = predicates(), predicates()
        os_select = (
            "'os' AS [family], [resource_id], [machine_name] AS [resource_name], "
            "CASE WHEN [source_type] = 'arc' THEN 'microsoft.hybridcompute/machines' "
            "ELSE 'microsoft.compute/virtualmachines' END AS [resource_type], "
            "CAST(NULL AS VARCHAR(1)) AS [tenant_id], [subscription_id], "
            "[resource_group], [environment], CAST(NULL AS VARCHAR(1)) AS [location], "
            "CAST(NULL AS VARCHAR(1)) AS [sku], CAST(NULL AS VARCHAR(1)) AS [tier], "
            "CAST(NULL AS VARCHAR(1)) AS [runtime], "
            "CAST(NULL AS VARCHAR(1)) AS [provisioning_state], "
            "[os_name], [os_version], [observed_at], [query_version], "
            "CAST(NULL AS VARCHAR(1)) AS [tags_json], "
            "CAST(NULL AS VARCHAR(1)) AS [provider_payload_json], "
            "[source_type] AS [ordering_source_type], 'os' AS [row_origin], "
            "CAST(NULL AS VARCHAR(1)) AS [resource_payload_hash]"
        )
        resource_select = (
            "[family], [resource_id], [resource_name], [resource_type], [tenant_id], "
            "[subscription_id], [resource_group], CAST(NULL AS VARCHAR(1)) AS [environment], "
            "[location], [sku], [tier], [runtime], [provisioning_state], [os_name], "
            "[os_version], [observed_at], [query_version], [tags_json], "
            "[provider_payload_json], [source_type] AS [ordering_source_type], "
            "'resource' AS [row_origin], [resource_payload_hash]"
        )
        # Main intentionally exposes both OS and provider observations. Do not
        # import the older reader's VM deduplication semantics into this API.
        return (
            (
                f"WITH [scoped] AS (SELECT {os_select} FROM {schema}.{os_table} WHERE {os_where} "
                f"UNION ALL SELECT {resource_select} FROM {schema}.{resource_table} "
                f"WHERE {resource_where})"
            ),
            tuple(parameters),
        )

    def list_resources(
        self, scope: Scope, *, family: str | None = None,
        resource_type: str | None = None, resource_type_exact: str | None = None,
        resource_id: str | None = None, sku: str | None = None, tier: str | None = None,
        os_name_exact: str | None = None, os_version_exact: str | None = None,
        offset: int = 0, limit: int = 100,
    ) -> InventoryResourcePage:
        """Execute parameterized generation/scope-first count and bounded page queries."""
        _require_scope(scope)
        _validate_page(offset, limit)
        for value in (
            family, resource_type, resource_type_exact, resource_id, sku, tier,
            os_name_exact, os_version_exact,
        ):
            if value is not None and not isinstance(value, str):
                raise TypeError("Inventory filters must be strings")
        if resource_type and (not resource_type.isascii() or not resource_type.isprintable()):
            raise InventoryQueryUnavailableError("SQL cannot represent this resource type filter")
        for value in (resource_type_exact, sku, tier):
            if value is not None and (
                not value or not value.isascii() or not value.isprintable()
            ):
                raise InventoryQueryUnavailableError("SQL cannot represent this PaaS group filter")
        for value in (os_name_exact, os_version_exact):
            if value is not None and (
                not value or not value.isascii() or not value.isprintable()
            ):
                raise InventoryQueryUnavailableError("SQL cannot represent this OS group filter")
        if resource_id is not None and (
            not resource_id or not resource_id.isascii() or not resource_id.isprintable()
        ):
            raise InventoryQueryUnavailableError("SQL cannot represent this resource identity")
        base, bound = self._base(scope)
        conditions: list[str] = []
        parameters = list(bound)
        if family:
            conditions.append(f"[family] COLLATE {_COLLATION} = ?")
            parameters.append(family)
        if resource_type:
            conditions.append(f"LOWER([resource_type] COLLATE {_COLLATION}) = ?")
            parameters.append(resource_type.casefold())
        if resource_type_exact is not None:
            conditions.append(f"[resource_type] COLLATE {_COLLATION} = ?")
            parameters.append(resource_type_exact)
        if resource_id is not None:
            conditions.append(f"LOWER([resource_id] COLLATE {_COLLATION}) = ?")
            parameters.append(resource_id.casefold())
        if sku is not None:
            conditions.append(
                f"COALESCE(NULLIF([sku], ''), 'Unknown') COLLATE {_COLLATION} = ?"
            )
            parameters.append(sku)
        if tier is not None:
            conditions.append(
                f"COALESCE(NULLIF([tier], ''), 'Unknown') COLLATE {_COLLATION} = ?"
            )
            parameters.append(tier)
        if os_name_exact is not None:
            conditions.append(f"[os_name] COLLATE {_COLLATION} = ?")
            parameters.append(os_name_exact)
        if os_version_exact is not None:
            conditions.append(f"[os_version] COLLATE {_COLLATION} = ?")
            parameters.append(os_version_exact)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        count = self._reader.query(
            f"{base} SELECT COUNT_BIG(*) AS [total_count] FROM [scoped]{where}",
            tuple(parameters), max_rows=1,
        )
        total = count[0].get("total_count") if len(count) == 1 else None
        if type(total) is not int or total < 0:
            raise InventoryQueryUnavailableError("Inventory SQL count is invalid")
        projection = ", ".join(f"[{field}]" for field in _SQL_FIELDS)
        rows = self._reader.query(
            f"{base} SELECT {projection} FROM [scoped]{where} "
            f"ORDER BY [family] COLLATE {_COLLATION}, [resource_id] COLLATE {_COLLATION}, "
            f"[row_origin] COLLATE {_COLLATION}, [ordering_source_type] COLLATE {_COLLATION} "
            "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY",
            (*parameters, offset, limit + 1), max_rows=limit + 1,
        )
        if len(rows) != min(limit + 1, max(0, total - offset)):
            raise InventoryQueryUnavailableError("Inventory SQL page does not match captured count")
        availability = self._availability(scope, self.generation)
        from .service import _status_warnings

        return InventoryResourcePage(
            resources=[_project(row, self._payload) for row in rows[:limit]],
            total=total, generation_id=self.generation, has_more=len(rows) > limit,
            family_availability=availability,
            warnings=tuple(_status_warnings(dict(availability))),
        )

    def list_software(
        self, scope: Scope, *, name: str, version: str, offset: int = 0, limit: int = 100
    ) -> InventorySoftwarePage:
        """Read an exact software group, scoped and bounded before pagination."""
        _require_scope(scope)
        _validate_page(offset, limit)
        if not all(
            isinstance(value, str) and value and value.isascii() and value.isprintable()
            for value in (name, version)
        ):
            raise InventoryQueryUnavailableError("SQL cannot represent this software group")
        contract = generation_qualified_inventory_contracts()["inventory/software_observations"]
        table = (
            f"{_identifier(self._reader.endpoint.schema or 'dbo')}."
            f"{_identifier(contract.table_name)}"
        )
        conditions = [f"[product_generation_id] COLLATE {_COLLATION} = ?"]
        parameters: list[Any] = [self.generation]
        if not scope.is_satisfiable():
            conditions.append("1 = 0")
        elif subscriptions := sorted(scope.values("subscription")):
            conditions.append(
                f"[subscription_scope_key] COLLATE {_COLLATION} IN "
                f"({', '.join('?' for _ in subscriptions)})"
            )
            parameters.extend(subscriptions)
        conditions.extend((
            f"[software_name] COLLATE {_COLLATION} = ?",
            f"[software_version] COLLATE {_COLLATION} = ?",
        ))
        parameters.extend((name, version))
        where = " WHERE " + " AND ".join(conditions)
        count = self._reader.query(
            f"SELECT COUNT_BIG(*) AS [total_count] FROM {table}{where}",
            tuple(parameters), max_rows=1,
        )
        total = count[0].get("total_count") if len(count) == 1 else None
        if type(total) is not int or total < 0:
            raise InventoryQueryUnavailableError("Inventory SQL software count is invalid")
        projection = ", ".join(f"[{field}]" for field in SOFTWARE_SQL_FIELDS)
        rows = self._reader.query(
            f"SELECT {projection} FROM {table}{where} "
            f"ORDER BY LOWER([resource_id]) COLLATE {_COLLATION}, "
            f"LOWER([machine_name]) COLLATE {_COLLATION} "
            "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY",
            (*parameters, offset, limit + 1), max_rows=limit + 1,
        )
        if len(rows) != min(limit + 1, max(0, total - offset)):
            raise InventoryQueryUnavailableError(
                "Inventory SQL software page does not match captured count"
            )
        return InventorySoftwarePage(rows[:limit], total, self.generation)


@dataclass(frozen=True)
class InventoryScanBatch:
    """A bounded portion of a single immutable inventory product generation."""

    resources: list[dict[str, Any]]
    generation_id: str
    total: int
    complete: bool


def _containment_rows(rows: Iterator[Mapping[str, Any]]) -> list[dict[str, Any]]:
    containment: dict[str, dict[str, Any]] = {}
    for row in rows:
        subscription_id = str(row.get("subscription_id") or "").strip()
        resource_group = str(row.get("resource_group") or "").strip()
        if not subscription_id:
            continue
        subscription_key = f"/subscriptions/{subscription_id}".casefold()
        containment.setdefault(
            subscription_key,
            {
                "id": subscription_key,
                "kind": "subscription",
                "parent_id": None,
                "subscription_id": subscription_id,
            },
        )
        if resource_group:
            group_key = f"{subscription_key}/resourcegroups/{resource_group}".casefold()
            containment.setdefault(
                group_key,
                {
                    "id": group_key,
                    "kind": "resource_group",
                    "parent_id": subscription_key,
                    "subscription_id": subscription_id,
                    "resource_group": resource_group,
                },
            )
    return sorted(containment.values(), key=lambda item: item["id"])
