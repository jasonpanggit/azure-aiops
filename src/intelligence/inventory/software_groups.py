"""SQL-native grouped installed-software read model.

Fabric SQL computes the installation counts. The API never loads an inventory
snapshot: it issues one bounded aggregate query over the generation-pinned
product table, applies the repository's current software mappings to those
aggregated rows (a mapping depends only on columns that are in the grouping
grain, so the result is exact), and assembles the response shape the API has
always returned.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from api.scope import Scope

from .fabric_contracts import generation_qualified_inventory_contracts
from .models import InventorySourceStatus
from .query_adapter import (
    _COLLATION,
    SOFTWARE_SQL_FIELDS,
    InventoryQueryUnavailableError,
    InventorySoftwarePage,
    InventorySqlReader,
    _identifier,
    _validate_page,
    environment_pushdown,
    read_scoped_table,
)
from .scope_attribution import scope_dimension_warnings
from .scope_predicate import scope_predicate, scope_row_matches
from .software_normalization import scopes_overlap

SOFTWARE_GROUP_ENGINE = "intelligence.inventory.SqlSoftwareGroupReader"
_MAX_FACT_ROWS = 50_000
_FACET_FIELDS = ("software_name", "publisher", "source_type")
_SEARCH_FIELDS = ("software_name", "software_version")
_SUMMARY_FIELDS = ("machine_count", "install_count", "unlinked_count", "resource_count")


@dataclass(frozen=True)
class SoftwareReadMetadata:
    """Generation metadata that is not stored in the product table."""

    generation_id: str
    observed_at: str
    query_version: str


@dataclass(frozen=True)
class _Fact:
    software_name: str
    software_version: str
    raw_name: str
    raw_version: str
    publisher: str
    subscription_id: str
    environment: str
    source_type: str
    join_status: str
    installs: int


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def matching_mapping(
    raw_name: str, raw_version: str, publisher: str, subscription_id: str, environment: str,
    mappings: Sequence[Any],
) -> Any | None:
    """Return the first mapping for a raw identity whose scope overlaps the row's scope."""
    row_scope = Scope.from_mapping({
        "subscription": [subscription_id] if subscription_id else [],
        "environment": [environment] if environment else [],
    })
    for mapping in mappings:
        if (
            mapping.raw_name == raw_name and mapping.raw_version == raw_version
            and mapping.publisher == publisher
            and scopes_overlap(row_scope, Scope.from_mapping(mapping.scope_predicate))
        ):
            return mapping
    return None


def _scope_predicate(scope: Scope, parameters: list[Any], *, environment: bool = True) -> str:
    """The software-family clause of the one shared scope predicate."""
    predicate = scope_predicate(scope, "software", environment=environment)
    parameters.extend(predicate.parameters)
    return predicate.clause or "1 = 1"


def _scope_qualification(scope: Scope) -> dict[str, Any]:
    if scope.values("subscription_connection"):
        return {
            "status": "unsupported",
            "unsupported_dimensions": ["subscription_connection"],
            "reason": "connection_attribution_unavailable",
        }
    return {"status": "supported", "unsupported_dimensions": []}


def _scope_warnings(scope: Scope) -> list[str]:
    warnings = scope_dimension_warnings(scope, ("software",))
    if _scope_qualification(scope)["status"] == "unsupported":
        warnings.append(
            "Published inventory lacks trusted connection attribution; "
            "empty scoped results do not establish zero resources for this connection."
        )
    return warnings


def _status_warnings(statuses: dict[str, dict[str, Any]]) -> list[str]:
    return [
        f"{source} inventory source is {payload['state']}; results may be incomplete."
        for source, payload in statuses.items()
        if payload["state"] != "ready"
    ]


def _group_values(group: dict[str, Any], field: str) -> list[str]:
    value = group.get({"source_type": "source_types", "publisher": "publishers"}.get(field, field))
    return [str(item) for item in (value if isinstance(value, list) else [value]) if item]


def _page(
    groups: list[dict[str, Any]], offset: int, limit: int, query: str, filters: dict[str, str],
) -> dict[str, Any]:
    if set(filters) - set(_FACET_FIELDS):
        raise ValueError("Unknown grouped inventory filter")
    facets = {
        field: [
            {"value": value, "count": count}
            for value, count in sorted(Counter(
                value for group in groups for value in set(_group_values(group, field))
            ).items())
        ]
        for field in _FACET_FIELDS
    }
    wanted = query.strip().casefold()
    matching = [
        group for group in groups
        if wanted in " ".join(str(group.get(field) or "") for field in _SEARCH_FIELDS).casefold()
        and all(
            not value or value.casefold() in {item.casefold() for item in _group_values(group, field)}
            for field, value in filters.items()
        )
    ]
    summary = {
        field: sum(int(group.get(field) or 0) for group in matching) for field in _SUMMARY_FIELDS
    }
    summary.update({
        "review_group_count": 0, "expired_machine_count": 0,
        "expiring_machine_count": 0, "provider_count": 0,
    })
    return {
        "groups": matching[offset: offset + limit],
        "facets": facets, "represented_group_count": len(groups), "summary": summary,
        "total": len(matching),
    }


class SqlSoftwareGroupReader:
    """Answer grouped-software requests from Fabric SQL only."""

    def __init__(
        self, *, reader: InventorySqlReader, generation: str,
        metadata: Callable[[], SoftwareReadMetadata],
        mappings: Callable[[], Sequence[Any]],
    ) -> None:
        if not isinstance(generation, str) or not generation.strip():
            raise InventoryQueryUnavailableError("No active inventory product generation")
        self._reader = reader
        self._generation = generation
        self._metadata = metadata
        self._mappings = mappings

    def _facts(self, scope: Scope) -> list[_Fact]:
        if scope_predicate(scope, "software").never:
            return []
        environment_in_python = not environment_pushdown(self._reader, self._generation, scope)
        contracts = generation_qualified_inventory_contracts()
        schema = _identifier(self._reader.endpoint.schema or "dbo")
        table = _identifier(contracts["inventory/software_observations"].table_name)
        parameters: list[Any] = [self._generation]
        where = (
            f"[product_generation_id] COLLATE {_COLLATION} = ? AND "
            f"{_scope_predicate(scope, parameters, environment=not environment_in_python)}"
        )
        columns = (
            "[software_name], [software_version], [raw_software_name], [raw_software_version], "
            "[publisher], [subscription_id], [environment], [source_type], [join_status]"
        )
        rows = self._reader.query(
            f"SELECT {columns}, COUNT_BIG(*) AS [install_count] FROM {schema}.{table} "
            f"WHERE {where} GROUP BY {columns}",
            tuple(parameters), max_rows=_MAX_FACT_ROWS,
        )
        facts: list[_Fact] = []
        for row in rows:
            count = row.get("install_count")
            if type(count) is not int or count < 0:
                raise InventoryQueryUnavailableError("Inventory SQL software count is invalid")
            # An environment SQL cannot compare is matched here, as the in-memory service does.
            if environment_in_python and not scope_row_matches(scope, row, "software"):
                continue
            facts.append(_Fact(
                _text(row["software_name"]), _text(row["software_version"]),
                _text(row["raw_software_name"]), _text(row["raw_software_version"]),
                _text(row["publisher"]), _text(row["subscription_id"]), _text(row["environment"]),
                _text(row["source_type"]), _text(row["join_status"]), count,
            ))
        return facts

    def _source_status(self, installs: int, metadata: SoftwareReadMetadata) -> dict[str, dict[str, Any]]:
        contracts = generation_qualified_inventory_contracts()
        schema = _identifier(self._reader.endpoint.schema or "dbo")
        table = _identifier(contracts["inventory/software_source_status"].table_name)
        rows = self._reader.query(
            "SELECT [source_type], [state], [observed_at], [query_version], [row_count], "
            f"[error], [workspace_count] FROM {schema}.{table} "
            f"WHERE [product_generation_id] COLLATE {_COLLATION} = ?",
            (self._generation,), max_rows=64,
        )
        statuses = [
            InventorySourceStatus(
                source_type=_text(row["source_type"]), state=_text(row["state"]),
                observed_at=_text(row["observed_at"]), query_version=_text(row["query_version"]),
                row_count=int(row["row_count"] or 0), error=_text(row["error"]),
                workspace_count=int(row["workspace_count"] or 0),
            )
            for row in rows
        ] or [InventorySourceStatus(
            source_type="logs", state="ready", observed_at=metadata.observed_at,
            query_version=metadata.query_version, row_count=installs,
        )]
        return {item.source_type: {**item.to_dict(), "row_count": installs} for item in statuses}

    def _effective(self, fact: _Fact, mappings: Sequence[Any]) -> tuple[str, str] | None:
        mapping = matching_mapping(
            fact.raw_name, fact.raw_version, fact.publisher, fact.subscription_id,
            fact.environment, mappings,
        )
        if mapping is None:
            return fact.software_name, fact.software_version
        if mapping.status != "approved":
            return None
        return mapping.canonical_name, mapping.canonical_version

    def _first_seen_rank(
        self, scope: Scope, mappings: Sequence[Any], grouped: dict[str, Any]
    ) -> dict[str, int]:
        """Order groups whose keys casefold equal as the in-memory service first meets them.

        The service orders keys by casefold and breaks ties by the position of each
        group's first row in its rows sorted by casefolded name, version, resource id and
        machine name. SQL cannot sort by casefold, so only when keys actually tie are the
        scope's installations read, bounded, to rank them in Python.
        """
        folded: dict[str, list[str]] = {}
        for key in grouped:
            folded.setdefault(key.casefold(), []).append(key)
        tied = {key for keys in folded.values() if len(keys) > 1 for key in keys}
        if not tied:
            return {}
        best: dict[str, tuple[str, ...]] = {}
        for row in read_scoped_table(
            self._reader, self._generation, scope, "software",
            (
                "software_name", "software_version", "raw_software_name",
                "raw_software_version", "publisher", "resource_id", "machine_name",
                "source_type", "join_status",
            ),
            max_rows=_MAX_FACT_ROWS,
        ):
            fact = _Fact(
                _text(row["software_name"]), _text(row["software_version"]),
                _text(row["raw_software_name"]), _text(row["raw_software_version"]),
                _text(row["publisher"]), _text(row["subscription_id"]),
                _text(row["environment"]), "", "", 1,
            )
            effective = self._effective(fact, mappings)
            if effective is None or f"{effective[0]}|{effective[1]}" not in tied:
                continue
            key = f"{effective[0]}|{effective[1]}"
            order = (
                effective[0].casefold(), effective[1].casefold(),
                _text(row["resource_id"]).casefold(), _text(row["machine_name"]).casefold(),
            )
            if key not in best or order < best[key]:
                best[key] = order
        return {key: position for position, key in enumerate(sorted(best, key=best.__getitem__))}

    def collection(
        self, scope: Scope, *, offset: int = 0, limit: int = 100, query: str = "",
        filters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Return the grouped installed-software page, qualified by Fabric SQL."""
        if not isinstance(scope, Scope):
            raise TypeError("Inventory queries require a server-derived Scope")
        _validate_page(offset, limit)
        metadata = self._metadata()
        mappings = tuple(self._mappings())
        grouped: dict[str, dict[str, Any]] = {}
        installs = 0
        for fact in self._facts(scope):
            effective = self._effective(fact, mappings)
            if effective is None:
                continue
            name, version = effective
            installs += fact.installs
            group = grouped.setdefault(f"{name}|{version}", {
                "software_name": name, "software_version": version, "install_count": 0,
                "linked_count": 0, "unlinked_count": 0, "source_types": set(), "publishers": set(),
            })
            group["install_count"] += fact.installs
            group["linked_count"] += fact.installs if fact.join_status == "linked" else 0
            group["unlinked_count"] += fact.installs if fact.join_status == "unlinked" else 0
            if fact.source_type:
                group["source_types"].add(fact.source_type)
            if fact.publisher:
                group["publishers"].add(fact.publisher)
        rank = self._first_seen_rank(scope, mappings, grouped)
        groups = []
        for key, group in sorted(
            grouped.items(), key=lambda pair: (pair[0].casefold(), rank.get(pair[0], 0))
        ):
            source_types = sorted(group["source_types"])
            if group["unlinked_count"]:
                source_types.append("unlinked")
            groups.append({
                "key": key, "software_name": group["software_name"],
                "software_version": group["software_version"],
                "install_count": group["install_count"], "source_types": source_types,
                "linked_count": group["linked_count"], "unlinked_count": group["unlinked_count"],
                "publishers": sorted(group["publishers"]),
            })
        page = _page(groups, offset, limit, query, filters or {})
        statuses = self._source_status(installs, metadata)
        contracts = generation_qualified_inventory_contracts()
        return {
            "data": {
                "groups": page["groups"], "facets": page["facets"],
                "represented_group_count": page["represented_group_count"],
                "summary": page["summary"], "source_status": statuses,
                "observed_at": metadata.observed_at, "query_version": metadata.query_version,
                "generation_id": metadata.generation_id, "requested_scope": scope.to_dict(),
                "scope_qualification": _scope_qualification(scope),
            },
            "total": page["total"], "evidence": [],
            "warnings": [*_status_warnings(statuses), *_scope_warnings(scope)],
            "product_generation_id": self._generation,
            "source_engine": SOFTWARE_GROUP_ENGINE,
            "source_table": contracts["inventory/software_observations"].table_name,
        }


_DETAIL_FACT_ROWS = 10_000
_DETAIL_MAPPED_CELLS = 100
_CELL_COLUMNS = (
    "software_name", "software_version", "raw_software_name", "raw_software_version",
    "publisher", "subscription_id", "environment",
)


def _equals(columns: Sequence[str]) -> str:
    return " AND ".join(f"[{column}] COLLATE {_COLLATION} = ?" for column in columns)


def _sql_equal_safe(values: Sequence[str]) -> bool:
    """Binary SQL equality equals Python's for any text except values ending in spaces."""
    return all(value == value.rstrip(" ") for value in values)


# Python orders a group's rows by casefolded identity; SQL LOWER matches that only for ASCII.
ORDERING_UNSAFE = (
    "MAX(CASE WHEN "
    f"[resource_id] COLLATE {_COLLATION} LIKE '%[^ -~]%' OR "
    f"[machine_name] COLLATE {_COLLATION} LIKE '%[^ -~]%' THEN 1 ELSE 0 END)"
)


def list_software_exact(
    reader: InventorySqlReader, generation: str, scope: Scope, *, name: str, version: str,
    mappings: Sequence[Any], offset: int = 0, limit: int = 100,
) -> InventorySoftwarePage:
    """Read one effective software group with every comparison and ordering done in Python.

    SQL only narrows by subscription; a bounded read of the scope's installations is
    mapped with the same ``matching_mapping`` and ordered by casefolded resource id and
    machine name, exactly as the in-memory service does. Used whenever SQL could not
    compare the group, mapping, environment or ordering text exactly.
    """
    rows = read_scoped_table(
        reader, generation, scope, "software", SOFTWARE_SQL_FIELDS, max_rows=_MAX_FACT_ROWS
    )
    selected: list[dict[str, Any]] = []
    for row in rows:
        mapping = matching_mapping(
            _text(row["raw_software_name"]), _text(row["raw_software_version"]),
            _text(row["publisher"]), _text(row["subscription_id"]), _text(row["environment"]),
            mappings,
        )
        if mapping is None:
            effective: tuple[str, str] | None = (
                _text(row["software_name"]), _text(row["software_version"])
            )
        elif mapping.status != "approved":
            effective = None
        else:
            effective = (mapping.canonical_name, mapping.canonical_version)
        if effective == (name, version):
            selected.append(_apply_mapping(row, name, version, mappings))
    selected.sort(key=lambda row: (
        _text(row["resource_id"]).casefold(), _text(row["machine_name"]).casefold()
    ))
    return InventorySoftwarePage(selected[offset : offset + limit], len(selected), generation)


def list_software_with_mappings(
    reader: InventorySqlReader, generation: str, scope: Scope, *, name: str, version: str,
    mappings: Sequence[Any], offset: int = 0, limit: int = 100,
) -> InventorySoftwarePage:
    """Read one effective software group from SQL, applying live mapping decisions.

    A mapping depends only on columns of the group-by grain (raw identity,
    publisher, subscription, environment), so one bounded aggregate decides
    which cells belong to the group; the exact observation page is then read
    with a predicate built from the few mapping-affected cells. Rows whose
    first matching mapping is not approved are hidden, as in the legacy service.
    """
    _validate_page(offset, limit)
    if not all(isinstance(value, str) and value for value in (name, version)):
        raise InventoryQueryUnavailableError("SQL cannot represent this software group")
    triples = sorted({
        (item.raw_name, item.raw_version, item.publisher) for item in mappings
        if item.status == "approved" and item.canonical_name == name
        and item.canonical_version == version
    })
    if len(triples) > _DETAIL_MAPPED_CELLS:
        raise InventoryQueryUnavailableError("SQL cannot represent these software mappings")
    if scope_predicate(scope, "software").never:
        return InventorySoftwarePage([], 0, generation)

    def exact() -> InventorySoftwarePage:
        return list_software_exact(
            reader, generation, scope, name=name, version=version, mappings=mappings,
            offset=offset, limit=limit,
        )

    if (
        not environment_pushdown(reader, generation, scope)
        or not _sql_equal_safe((name, version, *(value for triple in triples for value in triple)))
    ):
        return exact()
    contract = generation_qualified_inventory_contracts()["inventory/software_observations"]
    table = f"{_identifier(reader.endpoint.schema or 'dbo')}.{_identifier(contract.table_name)}"

    parameters: list[Any] = [generation]
    scoped = f"[product_generation_id] COLLATE {_COLLATION} = ? AND {_scope_predicate(scope, parameters)}"
    base = _equals(("software_name", "software_version"))
    candidates = [f"({base})"]
    parameters.extend((name, version))
    for triple in triples:
        candidates.append(f"({_equals(('raw_software_name', 'raw_software_version', 'publisher'))})")
        parameters.extend(triple)
    columns = ", ".join(f"[{column}]" for column in _CELL_COLUMNS)
    cells = reader.query(
        f"SELECT {columns}, COUNT_BIG(*) AS [install_count] FROM {table} "
        f"WHERE {scoped} AND ({' OR '.join(candidates)}) GROUP BY {columns}",
        tuple(parameters), max_rows=_DETAIL_FACT_ROWS,
    )

    expected_total = 0
    hidden: list[tuple[str, ...]] = []
    remapped: list[tuple[str, ...]] = []
    for cell in cells:
        count = cell.get("install_count")
        if type(count) is not int or count < 0:
            raise InventoryQueryUnavailableError("Inventory SQL software count is invalid")
        values = tuple(_text(cell[column]) for column in _CELL_COLUMNS)
        base_name, base_version, raw_name, raw_version, publisher, subscription, environment = values
        mapping = matching_mapping(
            raw_name, raw_version, publisher, subscription, environment, mappings
        )
        if mapping is None:
            effective = (base_name, base_version)
        elif mapping.status != "approved":
            effective = None
        else:
            effective = (mapping.canonical_name, mapping.canonical_version)
        if mapping is not None:
            if not _sql_equal_safe(values):
                return exact()
            if (base_name, base_version) == (name, version):
                hidden.append(values[2:])
            if effective == (name, version):
                remapped.append(values)
        if effective == (name, version):
            expected_total += count
    if len(hidden) + len(remapped) > _DETAIL_MAPPED_CELLS:
        raise InventoryQueryUnavailableError("SQL cannot represent these software mappings")
    if not expected_total:
        return InventorySoftwarePage([], 0, generation)

    parameters = [generation]
    scoped = f"[product_generation_id] COLLATE {_COLLATION} = ? AND {_scope_predicate(scope, parameters)}"
    included = f"({base})"
    parameters.extend((name, version))
    if hidden:
        raw_cell = _equals(_CELL_COLUMNS[2:])
        included += f" AND NOT ({' OR '.join(f'({raw_cell})' for _ in hidden)})"
        for values in hidden:
            parameters.extend(values)
    included = f"({included})"
    if remapped:
        full_cell = _equals(_CELL_COLUMNS)
        included += f" OR {' OR '.join(f'({full_cell})' for _ in remapped)}"
        for values in remapped:
            parameters.extend(values)
    where = f" WHERE {scoped} AND ({included})"
    count_rows = reader.query(
        f"SELECT COUNT_BIG(*) AS [total_count], {ORDERING_UNSAFE} AS [ordering_unsafe] "
        f"FROM {table}{where}",
        tuple(parameters), max_rows=1,
    )
    total = count_rows[0].get("total_count") if len(count_rows) == 1 else None
    if type(total) is not int or total < 0:
        raise InventoryQueryUnavailableError("Inventory SQL software count is invalid")
    if total != expected_total:
        raise InventoryQueryUnavailableError("Inventory SQL software mapped cells do not match the count")
    if count_rows[0].get("ordering_unsafe"):
        return exact()
    projection = ", ".join(f"[{field}]" for field in SOFTWARE_SQL_FIELDS)
    rows = reader.query(
        f"SELECT {projection} FROM {table}{where} "
        f"ORDER BY LOWER([resource_id]) COLLATE {_COLLATION}, "
        f"LOWER([machine_name]) COLLATE {_COLLATION} "
        "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY",
        (*parameters, offset, limit + 1), max_rows=limit + 1,
    )
    if len(rows) != min(limit + 1, max(0, total - offset)):
        raise InventoryQueryUnavailableError("Inventory SQL software page does not match captured count")
    return InventorySoftwarePage(
        [_apply_mapping(row, name, version, mappings) for row in rows[:limit]], total, generation
    )


def _apply_mapping(
    row: dict[str, Any], name: str, version: str, mappings: Sequence[Any]
) -> dict[str, Any]:
    mapping = matching_mapping(
        _text(row["raw_software_name"]), _text(row["raw_software_version"]),
        _text(row["publisher"]), _text(row["subscription_id"]), _text(row["environment"]),
        mappings,
    )
    if mapping is None:
        projected = dict(row)
    elif mapping.status != "approved":
        raise InventoryQueryUnavailableError("Inventory SQL software row is hidden by a mapping")
    else:
        projected = {
            **row, "software_name": mapping.canonical_name,
            "software_version": mapping.canonical_version,
            "canonical_identity": mapping.canonical_identity, "mapping_id": mapping.mapping_id,
            "mapping_status": mapping.status, "mapping_revision": mapping.revision,
            "mapping_method": mapping.method, "mapping_confidence": mapping.confidence,
            "mapping_source_timestamp": mapping.source_timestamp,
        }
    if (projected["software_name"], projected["software_version"]) != (name, version):
        raise InventoryQueryUnavailableError("Inventory SQL software row is outside the group")
    return projected


__all__ = [
    "ORDERING_UNSAFE", "SOFTWARE_GROUP_ENGINE", "SoftwareReadMetadata", "SqlSoftwareGroupReader",
    "list_software_exact", "list_software_with_mappings", "matching_mapping",
]
