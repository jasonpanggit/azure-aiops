"""SQL availability qualification preserving current-main's source-status semantics."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable, Mapping
from typing import Any

from api.scope import Scope

from .fabric_contracts import generation_qualified_inventory_contracts
from .query_adapter import (
    _COLLATION,
    InventoryQueryUnavailableError,
    InventorySqlReader,
    _identifier,
    _require_scope,
    environment_pushdown,
    read_scoped_table,
)
from .scope_predicate import scope_cache_key, scope_predicate
from .service import InventoryService


class FabricSqlInventoryAvailability:
    """Qualify scoped SQL family counts against a bounded verified source service.

    Main's family states are global source-status projections; its API replaces
    their counts using authorized facets. Keep that contract rather than copying
    the older checkout's incompatible status aggregation implementation.
    """

    def __init__(
        self,
        *,
        reader: InventorySqlReader,
        generation: str,
        source: InventoryService,
        ttl_seconds: float = 60.0,
        max_entries: int = 128,
        monotonic: Callable[[], float] = time.monotonic,
        published_software_counts: bool = False,
        availability: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        self._reader = reader
        self._generation = generation
        self._source = source
        # The published availability the served port reports; the per-request comparison
        # against the source's own then reconciles it.
        self._availability = availability
        # Published software rows are mapping-independent; the mapped projection drops
        # rejected and suggested rows, so it is only comparable when mappings are empty.
        self._published_software = published_software_counts
        # SQL counts of an immutable generation per exact scope; the comparison
        # with the in-memory source is still made on every request.
        self._ttl = ttl_seconds
        self._max_entries = max_entries
        self._monotonic = monotonic
        self._counts: OrderedDict[Hashable, tuple[float, tuple[int, ...]]] = OrderedDict()
        self._lock = threading.Lock()

    def __call__(self, scope: Scope, generation: str) -> Mapping[str, Any]:
        """Reject scoped count mismatches; return main's unchanged family state contract."""
        _require_scope(scope)
        if generation != self._generation:
            raise InventoryQueryUnavailableError("Inventory availability generation mismatch")
        expected = (
            len(self._source._scoped(scope)),
            self._expected_software_count(scope),
            len(self._source._scoped_resources(scope, family="paas")),
        )
        key = scope_cache_key(scope)
        cached = self._cached_counts(key)
        actual = cached if cached is not None else self._query_counts(scope)
        if actual != expected:
            # Never keep a failing entry: the next request re-queries SQL.
            self._forget_counts(key)
            raise InventoryQueryUnavailableError("Inventory scoped family count mismatch")
        if cached is None:
            self._remember_counts(key, actual)
        if self._availability is not None:
            return self._availability()
        return self._source.family_availability()

    def _expected_software_count(self, scope: Scope) -> int:
        if not self._published_software:
            return len(self._source._scoped_software(scope))
        from api.scope import scope_attributes

        return sum(
            1 for row in self._source.snapshot.software_observations
            if scope.matches(scope_attributes({
                "subscription_id": row.subscription_id,
                "environment": row.environment,
                "resource_group": row.resource_group,
            }))
        )

    def _cached_counts(self, key: Hashable) -> tuple[int, ...] | None:
        with self._lock:
            hit = self._counts.get(key)
            if hit is None:
                return None
            if self._monotonic() - hit[0] >= self._ttl:
                del self._counts[key]
                return None
            self._counts.move_to_end(key)
            return hit[1]

    def _remember_counts(self, key: Hashable, counts: tuple[int, ...]) -> None:
        if self._max_entries <= 0 or self._ttl <= 0:
            return
        with self._lock:
            self._counts[key] = (self._monotonic(), counts)
            self._counts.move_to_end(key)
            while len(self._counts) > self._max_entries:
                self._counts.popitem(last=False)

    def _forget_counts(self, key: Hashable) -> None:
        with self._lock:
            self._counts.pop(key, None)

    def _query_counts(self, scope: Scope) -> tuple[int, ...]:
        schema = _identifier(self._reader.endpoint.schema or "dbo")
        contracts = generation_qualified_inventory_contracts()
        counts: list[int] = []
        for name, family in (
            ("inventory/os_observations", "os"),
            ("inventory/software_observations", "software"),
            ("inventory/resource_observations", "paas"),
        ):
            predicate = scope_predicate(scope, family)
            if predicate.never:
                counts.append(0)
                continue
            if family != "paas" and not environment_pushdown(
                self._reader, self._generation, scope
            ):
                # An environment SQL cannot compare is matched in Python over the
                # scope's subscription-narrowed rows, as the in-memory service does.
                counts.append(len(read_scoped_table(
                    self._reader, self._generation, scope, family, ("subscription_id",),
                )))
                continue
            parameters: list[Any] = [self._generation]
            conditions = [f"[product_generation_id] COLLATE {_COLLATION} = ?"]
            if family == "paas":
                conditions.append(f"[family] COLLATE {_COLLATION} = ?")
                parameters.append("paas")
            conditions.extend(predicate.conditions())
            parameters.extend(predicate.parameters)
            rows = self._reader.query(
                f"SELECT COUNT_BIG(*) AS [total_count] FROM "
                f"{schema}.{_identifier(contracts[name].table_name)} "
                f"WHERE {' AND '.join(conditions)}",
                tuple(parameters), max_rows=1,
            )
            actual = rows[0].get("total_count") if len(rows) == 1 else None
            if type(actual) is not int:
                raise InventoryQueryUnavailableError("Inventory scoped family count mismatch")
            counts.append(actual)
        return tuple(counts)
