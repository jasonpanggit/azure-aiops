"""Generation-pinned, scope-first SQL reads of the inventory product."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Protocol

from api.scope import Scope, scope_attributes

from .fabric_contracts import generation_qualified_inventory_contracts
from .scope_predicate import (
    SQL_COLLATION,
    ObservationFamily,
    scope_environment_selected,
    scope_environment_values_sql_comparable,
    scope_predicate,
    scope_row_matches,
)
from .text_parity import facets_for_rows, listing_row_matches, sql_text_safe

if TYPE_CHECKING:
    from fabric.telemetry import FabricMetrics

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_COLLATION = SQL_COLLATION
_MAX_SOFTWARE_ROWS = 50_000
_MAX_FACET_ROWS = 50_000
_MAX_GROUP_ROWS = 10_000
_MAX_SCAN_ROWS = 50_000
_MACHINE_ID_CHUNK = 500
_OS_MACHINE_COLUMNS = (
    "resource_id", "machine_name", "source_type", "os_name", "os_version", "subscription_id",
    "resource_group", "environment", "observed_at", "source_status", "review_required",
    "query_version", "os_type", "image_publisher", "image_offer", "image_sku",
    "image_version", "computer_name", "machine_status",
)
_FACET_COLUMNS = ("family", "resource_type", "resource_group")
_OS_FIELDS = (
    "family", "resource_id", "resource_name", "resource_type", "subscription_id",
    "resource_group", "environment", "observed_at", "os_name", "os_version",
)
_RESOURCE_FIELDS = (
    "family", "resource_id", "resource_name", "resource_type", "tenant_id",
    "subscription_id", "resource_group", "location", "sku", "tier", "runtime",
    "provisioning_state", "os_name", "os_version", "observed_at", "query_version",
)
_QUERY_COLUMNS = ("resource_name", "resource_id", "resource_type")
_SQL_FIELDS = (
    "family", "resource_id", "resource_name", "resource_type", "tenant_id",
    "subscription_id", "resource_group", "environment", "location", "sku", "tier",
    "runtime", "provisioning_state", "os_name", "os_version", "observed_at",
    "query_version", "tags_json", "provider_payload_json", "ordering_source_type",
    "row_origin", "resource_payload_hash",
)


SOFTWARE_SQL_FIELDS = (
    "software_name", "software_version", "raw_software_name", "raw_software_version",
    "canonical_identity", "resource_id", "machine_name", "source_computer_id",
    "source_type", "join_status", "subscription_id", "resource_group", "environment",
    "publisher", "software_type", "observed_at", "mapping_id", "mapping_status",
    "mapping_revision", "mapping_method", "mapping_confidence", "mapping_source_timestamp",
)


class InventoryQueryUnavailableError(RuntimeError):
    """The inventory query cannot be safely served."""


class InventorySqlReader:
    """Translate SQL transport failures into the inventory availability contract."""

    def __init__(self, reader: Any) -> None:
        from azure.core.exceptions import AzureError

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
        # Per-generation answers about stored data (never per scope); see environment_text_comparable.
        self.environment_comparable: dict[str, bool] = {}

    def query(
        self, sql: str, parameters: tuple[Any, ...] = (), *, max_rows: int | None = None
    ) -> list[dict[str, Any]]:
        """Run one bounded SQL query, hiding upstream failure details."""
        try:
            return self._reader.query(sql, parameters, max_rows=max_rows)
        except self._errors as exc:
            raise InventoryQueryUnavailableError("Inventory SQL query is unavailable") from exc

    def column_names(self, table: str) -> set[str]:
        """Read a relation schema or report the SQL endpoint unavailable."""
        try:
            return self._reader.column_names(table)
        except self._errors as exc:
            raise InventoryQueryUnavailableError("Inventory SQL schema is unavailable") from exc


@dataclass(frozen=True)
class InventoryResourcePage:
    """A bounded page and exact total for a captured inventory generation.

    Availability is ``None`` unless supplied by an authoritative status reader;
    row counts alone cannot determine source availability.
    """

    resources: list[dict[str, Any]]
    total: int
    generation_id: str
    has_more: bool
    family_availability: Mapping[str, Any] | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class InventoryFacetsPage:
    """Whole-scope facet counts and represented rows from one product generation."""

    facets: dict[str, list[dict[str, Any]]]
    represented_count: int
    generation_id: str


@dataclass(frozen=True)
class InventoryPaasGroupPage:
    """A page of PaaS groups with whole-scope facets and summary."""

    data: dict[str, Any]
    total: int
    row_count: int
    generation_id: str


@dataclass(frozen=True)
class InventoryOsGroupPage:
    """Every scoped OS group (key, names, machine count, latest observation)."""

    groups: list[dict[str, Any]]
    generation_id: str


@dataclass(frozen=True)
class InventoryOsNarrativePage:
    """Scoped OS machine counts by name, version, source type and review flag."""

    groups: list[dict[str, Any]]
    generation_id: str


@dataclass(frozen=True)
class InventorySoftwareGroupPage:
    """A bounded page of canonical software groups from one product generation."""

    groups: list[dict[str, Any]]
    total: int
    generation_id: str
    observation_count: int


@dataclass(frozen=True)
class InventoryScanBatch:
    """A bounded portion of a single immutable inventory product generation."""

    resources: list[dict[str, Any]]
    generation_id: str
    total: int
    complete: bool


class InventoryQueryAdapter(Protocol):
    """Scope-required inventory query interface."""

    def list_resources(
        self, scope: Scope, *, family: str | None = None,
        resource_type: str | None = None, offset: int = 0, limit: int = 100,
    ) -> InventoryResourcePage:
        """Return a page within an already-authorized scope."""
        ...

    def get_resource(self, scope: Scope, resource_id: str) -> dict[str, Any] | None:
        """Find a resource only within the authorized scope."""
        ...

    def list_containment(self, scope: Scope) -> list[dict[str, Any]]:
        """Return the containment identities within the authorized scope."""
        ...

    def scan_resources(
        self, scope: Scope, *, batch_size: int = 500,
    ) -> Iterator[InventoryScanBatch]:
        """Scan one generation, preferring provider rows over matching OS rows.

        A bare OS row remains when its provider observation is missing. Consumers
        requiring full identity payloads must reject that incomplete row.
        """
        ...


class PinnableInventoryQueryAdapter(InventoryQueryAdapter, Protocol):
    """Inventory reader capable of binding all reads to one generation."""

    def pin_generation(self) -> PinnableInventoryQueryAdapter:
        """Return a reader bound to the captured generation."""
        ...

    def source_generation(self) -> str:
        """Return the verified source identity for the pinned generation."""
        ...


InventoryShadowReason = Literal[
    "availability", "containment", "count", "duplicate", "generation",
    "identity", "incomplete", "limit", "lookup", "order", "page",
    "projection", "scope", "unavailable", "warnings",
]


@dataclass(frozen=True)
class InventoryShadowReport:
    """Closed, non-identifying drift reasons for one bounded comparison."""

    reasons: tuple[InventoryShadowReason, ...]

    @property
    def blocks_cutover(self) -> bool:
        """Return whether this comparison detected drift or could not complete."""
        return bool(self.reasons)


def _shadow_scan(
    adapter: InventoryQueryAdapter, scope: Scope, generation: str, total: int
) -> list[dict[str, Any]] | None:
    rows: list[dict[str, Any]] = []
    batches = iter(adapter.scan_resources(scope, batch_size=512))
    for batch in batches:
        if (
            batch.generation_id != generation
            or type(batch.total) is not int
            or batch.total != total
            or type(batch.complete) is not bool
            or len(batch.resources) != min(512, total - len(rows))
        ):
            return None
        rows.extend(batch.resources)
        if batch.complete != (len(rows) == total):
            return None
        if batch.complete:
            return rows if next(batches, None) is None else None
    return None


def _shadow_projection_matches(
    actual: Mapping[str, Any] | None, scanned: Mapping[str, Any] | None
) -> bool:
    if actual is None or scanned is None:
        return actual is None and scanned is None
    if (
        set(actual) == set(_OS_FIELDS)
        and scanned.get("resource_type") in {
            "microsoft.compute/virtualmachines", "microsoft.hybridcompute/machines",
        }
        and "properties" in scanned
    ):
        # OS-specific names and environment originate from a different source.
        return all(
            actual.get(field) == scanned.get(field)
            for field in ("family", "resource_id", "resource_type", "subscription_id", "resource_group")
        )
    expected = dict(scanned)
    for field in ("tags", "properties"):
        if field in expected and expected[field] is None:
            expected[field] = {}
    return actual == expected


def compare_inventory_readers(
    old: PinnableInventoryQueryAdapter,
    new: PinnableInventoryQueryAdapter,
    scope: Scope,
    *,
    max_rows: int = 50_000,
    lookup_ids: tuple[str, ...] = (),
    metrics: FabricMetrics | None = None,
) -> InventoryShadowReport:
    """Compare one authorized scope across complete, generation-pinned readers.

    Coverage is capped and lookup checks are sampled. A matching report is not
    by itself authorization to change the serving reader or evidence of live
    performance and domain preservation.
    """
    report = _compare_inventory_readers(old, new, scope, max_rows=max_rows, lookup_ids=lookup_ids)
    if metrics is not None:
        metrics.record_inventory_shadow(reasons=report.reasons)
    return report


def _compare_inventory_readers(
    old: PinnableInventoryQueryAdapter,
    new: PinnableInventoryQueryAdapter,
    scope: Scope,
    *,
    max_rows: int,
    lookup_ids: tuple[str, ...],
) -> InventoryShadowReport:
    _require_scope(scope)
    if type(max_rows) is not int or not 1 <= max_rows <= 50_000:
        raise ValueError("shadow comparison limit must be between 1 and 50000")
    if (
        not isinstance(lookup_ids, tuple)
        or len(lookup_ids) > 16
        or any(not isinstance(value, str) or not value.strip() for value in lookup_ids)
    ):
        raise ValueError("shadow lookup IDs must be a tuple of at most 16 nonempty strings")
    captured_scope = Scope.from_mapping(scope.to_dict())
    reasons: set[InventoryShadowReason] = set()
    try:
        if not callable(getattr(old, "pin_generation", None)) or not callable(
            getattr(new, "pin_generation", None)
        ):
            return InventoryShadowReport(("generation",))
        old_reader, new_reader = old.pin_generation(), new.pin_generation()
        if not callable(getattr(old_reader, "source_generation", None)) or not callable(
            getattr(new_reader, "source_generation", None)
        ):
            return InventoryShadowReport(("generation",))
        old_source = old_reader.source_generation()
        new_source = new_reader.source_generation()
        old_page = old_reader.list_resources(captured_scope, limit=5)
        new_page = new_reader.list_resources(captured_scope, limit=5)
        if (
            not isinstance(old_source, str)
            or not old_source.strip()
            or old_source != new_source
            or not isinstance(old_page.generation_id, str)
            or not old_page.generation_id.strip()
            or not isinstance(new_page.generation_id, str)
            or not new_page.generation_id.strip()
        ):
            return InventoryShadowReport(("generation",))
        if (
            type(old_page.total) is not int
            or old_page.total < 0
            or type(new_page.total) is not int
            or new_page.total < 0
            or old_page.total != new_page.total
        ):
            return InventoryShadowReport(("count",))
        total = old_page.total
        if total > max_rows:
            return InventoryShadowReport(("limit",))
        if (
            old_page.family_availability is None
            or new_page.family_availability is None
            or old_page.family_availability != new_page.family_availability
        ):
            reasons.add("availability")
        if old_page.warnings != new_page.warnings:
            reasons.add("warnings")
        old_rows = _shadow_scan(old_reader, captured_scope, old_page.generation_id, total)
        new_rows = _shadow_scan(new_reader, captured_scope, new_page.generation_id, total)
        if old_rows is None or new_rows is None:
            reasons.add("incomplete")
            return InventoryShadowReport(tuple(sorted(reasons)))
        if old_page.resources != new_page.resources:
            reasons.add("page")
        for page, rows in ((old_page, old_rows), (new_page, new_rows)):
            if (
                len(page.resources) != min(5, total)
                or any(
                    not _shadow_projection_matches(actual, expected)
                    for actual, expected in zip(page.resources, rows[:5], strict=False)
                )
                or page.has_more != (total > 5)
            ):
                reasons.add("page")

        def identities(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
            result = []
            for row in rows:
                family, resource_id = row.get("family"), row.get("resource_id")
                if (
                    not isinstance(family, str)
                    or not family.strip()
                    or not isinstance(resource_id, str)
                    or not resource_id.strip()
                ):
                    reasons.add("identity")
                    continue
                if not captured_scope.matches(scope_attributes(row)):
                    reasons.add("scope")
                result.append((family.casefold(), resource_id.casefold()))
            if len(result) != len(set(result)):
                reasons.add("duplicate")
            return result

        old_ids, new_ids = identities(old_rows), identities(new_rows)
        if set(old_ids) != set(new_ids):
            reasons.add("identity")
        elif old_ids != new_ids:
            reasons.add("order")
        if (
            len(old_ids) == len(old_rows) == len(set(old_ids))
            and len(new_ids) == len(new_rows) == len(set(new_ids))
        ):
            old_by_id = dict(zip(old_ids, old_rows, strict=True))
            new_by_id = dict(zip(new_ids, new_rows, strict=True))
            if any(old_by_id[key] != new_by_id[key] for key in old_by_id.keys() & new_by_id.keys()):
                reasons.add("projection")

        old_containment = old_reader.list_containment(captured_scope)
        new_containment = new_reader.list_containment(captured_scope)
        if (
            old_containment != new_containment
            or old_containment != _containment_rows(iter(old_rows))
            or new_containment != _containment_rows(iter(new_rows))
        ):
            reasons.add("containment")
        if any(
            not captured_scope.matches(scope_attributes(row))
            for row in (*old_containment, *new_containment)
        ):
            reasons.add("scope")

        from .read_port import InventoryReadPort

        old_port, new_port = InventoryReadPort(old_reader), InventoryReadPort(new_reader)
        probes = tuple(dict.fromkeys(
            [
                row["resource_id"]
                for row in old_page.resources
                if isinstance(row.get("resource_id"), str) and row["resource_id"].strip()
            ]
            + list(lookup_ids)
        ))
        for resource_id in probes:
            old_result = old_port.get_resource(captured_scope, resource_id)
            new_result = new_port.get_resource(captured_scope, resource_id)
            if old_result != new_result:
                reasons.add("lookup")
            for result, rows, page, reader in (
                (old_result, old_rows, old_page, old_reader),
                (new_result, new_rows, new_page, new_reader),
            ):
                position = next(
                    (
                        index for index, row in enumerate(rows)
                        if isinstance(row.get("resource_id"), str)
                        and row["resource_id"].casefold() == resource_id.casefold()
                    ),
                    None,
                )
                expected = rows[position] if position is not None else None
                actual = (
                    {key: value for key, value in result.items() if key != "containment"}
                    if result is not None else None
                )
                page_row = next(
                    (
                        row for row in page.resources
                        if isinstance(row.get("resource_id"), str)
                        and row["resource_id"].casefold() == resource_id.casefold()
                    ),
                    None,
                )
                if page_row is None and position is not None:
                    sampled = reader.list_resources(captured_scope, offset=position, limit=1)
                    if (
                        sampled.generation_id != page.generation_id
                        or sampled.total != total
                        or sampled.has_more != (position + 1 < total)
                        or len(sampled.resources) != 1
                        or not _shadow_projection_matches(sampled.resources[0], expected)
                    ):
                        reasons.add("page")
                    else:
                        page_row = sampled.resources[0]
                if (
                    not _shadow_projection_matches(actual, expected)
                    or (page_row is not None and actual != page_row)
                ):
                    reasons.add("lookup")
            if any(
                result is not None and not captured_scope.matches(scope_attributes(result))
                for result in (old_result, new_result)
            ):
                reasons.add("scope")
    except (InventoryFallbackIncompleteError, InventoryQueryUnavailableError):
        reasons.add("unavailable")
    return InventoryShadowReport(tuple(sorted(reasons)))


class _PaasRow(NamedTuple):
    """The fields ``paas_group_dicts`` reads from one resource row."""

    resource_type: str
    sku: str
    tier: str


class _TextNotExact(Exception):
    """SQL cannot answer this request exactly; read a superset and match in Python."""


_LISTING_ORDER = (
    f"[family] COLLATE {_COLLATION}, [resource_id] COLLATE {_COLLATION}, "
    f"[row_origin] COLLATE {_COLLATION}, [ordering_source_type] COLLATE {_COLLATION}"
)
_SCAN_ORDER = (
    f"[family] COLLATE {_COLLATION}, [resource_id] COLLATE {_COLLATION}, "
    f"[ordering_source_type] COLLATE {_COLLATION}, [row_origin] COLLATE {_COLLATION}"
)


def _row_matches_filters(row: Mapping[str, Any], filters: Mapping[str, str | None]) -> bool:
    """Every ``list_resources`` filter for one raw row, by the in-memory service's rules."""
    from .models import _text

    if not listing_row_matches(
        row, family=filters.get("family"), resource_type=filters.get("resource_type"),
        resource_group=filters.get("resource_group"), query=filters.get("query"),
        resource_id=filters.get("resource_id"),
    ):
        return False
    exact = filters.get("resource_type_exact")
    if exact is not None and row.get("resource_type") != exact:
        return False
    for column in ("sku", "tier"):
        if filters.get(column) is not None and (row.get(column) or "Unknown") != filters[column]:
            return False
    for name, column, default in (
        ("os_name_exact", "os_name", "Unknown OS"), ("os_version_exact", "os_version", "Unknown"),
    ):
        if filters.get(name) is not None and _text(row.get(column), default) != filters[name]:
            return False
    return True


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError("Invalid inventory SQL identifier")
    return f"[{value}]"


def _unsafe_text(column: str, *, padding: bool = True) -> str:
    """Predicate for values SQL grouping cannot mirror: non-ASCII or trailing spaces."""
    predicate = f"[{column}] COLLATE {_COLLATION} LIKE '%[^ -~]%'"
    return f"({predicate} OR [{column}] LIKE '% ')" if padding else predicate


def _require_scope(scope: Scope) -> None:
    """Require a server-derived Scope; dimensions a family cannot attribute match nothing."""
    if not isinstance(scope, Scope):
        raise TypeError("Inventory queries require a server-derived Scope")


def _scope_matches_nothing(scope: Scope) -> bool:
    """True when no inventory row of any family can match, so SQL need not run."""
    return scope_predicate(scope, "os").never


def environment_text_comparable(reader: Any, generation: str) -> bool:
    """True when every stored OS/software environment is printable ASCII text.

    SQL ``LOWER``/``RTRIM`` equal Python ``strip().casefold()`` only for such text. The
    answer describes one immutable generation, not a scope, so it is cached per
    generation on the reader and never decides which rows a caller may see.
    """
    cache = getattr(reader, "environment_comparable", None)
    if cache is not None and generation in cache:
        return cache[generation]
    contracts = generation_qualified_inventory_contracts()
    schema = _identifier(getattr(getattr(reader, "endpoint", None), "schema", None) or "dbo")
    counts = " + ".join(
        f"(SELECT COUNT_BIG(*) FROM {schema}.{_identifier(contracts[name].table_name)} "
        f"WHERE [product_generation_id] COLLATE {_COLLATION} = ? "
        f"AND [environment] COLLATE {_COLLATION} LIKE '%[^ -~]%')"
        for name in ("inventory/os_observations", "inventory/software_observations")
    )
    rows = reader.query(f"SELECT {counts} AS [unsafe_count]", (generation, generation), max_rows=1)
    unsafe = rows[0].get("unsafe_count") if len(rows) == 1 else None
    if type(unsafe) is not int or unsafe < 0:
        raise InventoryQueryUnavailableError("Inventory SQL environment check is invalid")
    if cache is not None:
        cache[generation] = unsafe == 0
        while len(cache) > 4:
            cache.pop(next(iter(cache)))
    return unsafe == 0


def environment_pushdown(reader: Any, generation: str, scope: Scope) -> bool:
    """True when SQL may compare this scope's environment against stored text.

    Otherwise (a non-ASCII request value, or any stored non-ASCII environment in the
    generation) the environment clause is left out of SQL and every row's environment is
    matched in Python by ``scope_row_matches``, which is exactly what the in-memory
    service does.
    """
    return not scope_environment_selected(scope) or (
        scope_environment_values_sql_comparable(scope)
        and environment_text_comparable(reader, generation)
    )


def _validate_page(offset: int, limit: int) -> None:
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a nonnegative integer")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10_000:
        raise ValueError("limit must be between 1 and 10000")


def _capture_generation(provider: Callable[[], str]) -> str:
    generation = provider()
    if not isinstance(generation, str) or not generation.strip():
        raise InventoryQueryUnavailableError("No active inventory product generation")
    return generation


def _project(
    row: Mapping[str, Any],
    payload_provider: Callable[[str], tuple[str, str]] | None,
    *,
    scan: bool = False,
) -> dict[str, Any]:
    # The OS and resource relations have deliberately different API projections.
    if row.get("row_origin", row.get("family")) == "os":
        projected = {key: row.get(key) for key in _OS_FIELDS}
        if scan:
            return projected
        return {
            **projected,
            "environment": str(row.get("environment") or "").strip() or "Unknown",
            "source_type": row.get("ordering_source_type"),
        }
    from .models import decode_nullable_provider_payload, resource_payload_hash

    result = {key: row.get(key) for key in _RESOURCE_FIELDS}
    tags_json = row.get("tags_json")
    payload_json = row.get("provider_payload_json")
    expected = row.get("resource_payload_hash")
    if not isinstance(expected, str) or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
        raise InventoryQueryUnavailableError("Inventory SQL resource payload digest is invalid")
    try:
        digest = resource_payload_hash(tags_json, payload_json)
    except TypeError:
        digest = None
    if digest != expected:
        if payload_provider is None:
            raise InventoryQueryUnavailableError("Inventory SQL resource payload integrity mismatch")
        from .payload_store import InventoryPayloadUnavailableError

        try:
            tags_json, payload_json = payload_provider(expected)
            digest = resource_payload_hash(tags_json, payload_json)
        except (InventoryPayloadUnavailableError, TypeError, ValueError) as exc:
            raise InventoryQueryUnavailableError(
                "Inventory SQL resource payload recovery failed"
            ) from exc
        if digest != expected:
            raise InventoryQueryUnavailableError("Inventory SQL resource payload integrity mismatch")
    try:
        tags = decode_nullable_provider_payload(tags_json)
        properties = decode_nullable_provider_payload(payload_json)
    except (TypeError, ValueError) as exc:
        raise InventoryQueryUnavailableError("Inventory SQL resource payload is invalid") from exc
    result["tags"] = tags if scan else tags or {}
    result["properties"] = properties if scan else properties or {}
    return result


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


def _containment_ambiguous(pairs: Sequence[Mapping[str, Any]]) -> bool:
    """True when distinct spellings share one containment key, so row order picks the winner."""
    seen: dict[str, tuple[str, ...]] = {}
    for row in pairs:
        subscription_id = str(row.get("subscription_id") or "").strip()
        resource_group = str(row.get("resource_group") or "").strip()
        if not subscription_id:
            continue
        subscription_key = f"/subscriptions/{subscription_id}".casefold()
        keyed = [(subscription_key, (subscription_id,))]
        if resource_group:
            group_key = f"{subscription_key}/resourcegroups/{resource_group}".casefold()
            keyed.append((group_key, (subscription_id, resource_group)))
        if any(seen.setdefault(key, value) != value for key, value in keyed):
            return True
    return False


def read_scoped_table(
    reader: Any, generation: str, scope: Scope, family: Literal["os", "software"],
    columns: Sequence[str], *, max_rows: int | None = None,
) -> list[dict[str, Any]]:
    """Read the scoped rows of one environment-attributed product table, bounded.

    SQL narrows by subscription (and by environment only when SQL can compare it
    exactly); otherwise every row's environment is matched in Python by
    ``scope_row_matches``. A table scope above ``max_rows`` fails closed before any row
    is read. Used where text must be matched or ordered as Python does.
    """
    max_rows = _MAX_SCAN_ROWS if max_rows is None else max_rows
    environment_in_python = not environment_pushdown(reader, generation, scope)
    predicate = scope_predicate(scope, family, environment=not environment_in_python)
    if predicate.never:
        return []
    logical = {"os": "inventory/os_observations", "software": "inventory/software_observations"}
    table = (
        f"{_identifier(getattr(getattr(reader, 'endpoint', None), 'schema', None) or 'dbo')}."
        f"{_identifier(generation_qualified_inventory_contracts()[logical[family]].table_name)}"
    )
    where = " AND ".join(
        (f"[product_generation_id] COLLATE {_COLLATION} = ?", *predicate.conditions())
    )
    parameters = (generation, *predicate.parameters)
    count = reader.query(
        f"SELECT COUNT_BIG(*) AS [total_count] FROM {table} WHERE {where}",
        parameters, max_rows=1,
    )
    total = count[0].get("total_count") if len(count) == 1 else None
    if type(total) is not int or total < 0:
        raise InventoryQueryUnavailableError("Inventory SQL count is invalid")
    if total > max_rows:
        raise InventoryQueryUnavailableError("Inventory SQL table read exceeds its row bound")
    wanted = dict.fromkeys((*columns, "subscription_id", "environment"))
    rows = reader.query(
        f"SELECT {', '.join(f'[{column}]' for column in wanted)} FROM {table} WHERE {where}",
        parameters, max_rows=max_rows,
    )
    if len(rows) != total:
        raise InventoryQueryUnavailableError("Inventory SQL table read does not match the count")
    if environment_in_python:
        rows = [row for row in rows if scope_row_matches(scope, row, family)]
    return rows


@dataclass(frozen=True)
class InventorySoftwarePage:
    """A bounded page of SQL software observations from one product generation."""

    observations: list[dict[str, Any]]
    total: int
    generation_id: str


class FabricSqlInventoryQueryAdapter:
    """Read inventory shadow relations using one captured product generation.

    The optional availability provider must itself use the supplied generation
    and scope and return the full existing family-availability contract.
    The optional payload provider recovers oversized resource JSON by digest
    after the resource row has been selected within the authorized scope.

    Scans require an independent verifier that confirms the entire named
    generation is visible in SQL, including all expected rows. It must use
    authoritative generation evidence, not the pointer or scan query results.
    No real verifier is implemented here; runtime integration must provide one.
    """

    def __init__(
        self,
        *,
        reader: Any,
        active_generation_provider: Callable[[], str] | None = None,
        generation: str | None = None,
        family_availability_provider: Callable[[Scope, str], Mapping[str, Any]] | None = None,
        sql_generation_visibility_verifier: Callable[[str], bool] | None = None,
        resource_payload_provider: Callable[[str], tuple[str, str]] | None = None,
        software_status_provider: (
            Callable[[Scope, str, int], Mapping[str, Any]] | None
        ) = None,
        metrics: FabricMetrics | None = None,
    ) -> None:
        if (active_generation_provider is None) == (generation is None):
            raise ValueError("Provide exactly one of active_generation_provider or generation")
        if generation is not None:
            if not isinstance(generation, str) or not generation.strip():
                raise InventoryQueryUnavailableError("No active inventory product generation")
            fixed_generation = generation
            active_generation_provider = lambda: fixed_generation
        self.generation = generation
        self._reader = reader
        self._active_generation_provider = active_generation_provider
        self._family_availability_provider = family_availability_provider
        self._sql_generation_visibility_verifier = sql_generation_visibility_verifier
        self._resource_payload_provider = resource_payload_provider
        self._software_status_provider = software_status_provider
        self._metrics = metrics

    def pin_generation(self) -> FabricSqlInventoryQueryAdapter:
        """Capture a generation for subsequent list and lookup requests."""
        generation = _capture_generation(self._active_generation_provider)
        return FabricSqlInventoryQueryAdapter(
            reader=self._reader,
            active_generation_provider=lambda: generation,
            family_availability_provider=self._family_availability_provider,
            sql_generation_visibility_verifier=self._sql_generation_visibility_verifier,
            resource_payload_provider=self._resource_payload_provider,
            software_status_provider=self._software_status_provider,
            metrics=self._metrics,
        )

    def _query(
        self, operation: str, sql: str, parameters: tuple[Any, ...], *, max_rows: int
    ) -> list[dict[str, Any]]:
        if self._metrics is None:
            return self._reader.query(sql, parameters, max_rows=max_rows)
        started = time.perf_counter()
        rows: list[dict[str, Any]] | None = None
        try:
            rows = self._reader.query(sql, parameters, max_rows=max_rows)
            return rows
        finally:
            self._metrics.record_inventory_query(
                operation=operation,
                duration_seconds=time.perf_counter() - started,
                rows_materialized=len(rows) if rows is not None else 0,
                outcome="success" if rows is not None else "failure",
            )

    def source_generation(self) -> str:
        """Resolve the pinned product's source through its verified manifest."""
        generation = _capture_generation(self._active_generation_provider)
        manifest_for = getattr(self._sql_generation_visibility_verifier, "manifest_for", None)
        if not callable(manifest_for):
            raise InventoryQueryUnavailableError(
                "Inventory SQL source generation is not independently verified"
            )
        manifest = manifest_for(generation)
        source = getattr(manifest, "source_generation", None)
        if (
            getattr(manifest, "product_generation_id", None) != generation
            or not isinstance(source, str)
            or not source.strip()
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL source generation is invalid"
            )
        return source

    def software_source_status(
        self, scope: Scope, generation: str, observation_count: int
    ) -> Mapping[str, Any]:
        """Return the manifest-backed software source status for a scoped read."""
        provider = self._software_status_provider
        if provider is None:
            raise InventoryQueryUnavailableError(
                "Inventory SQL software source status is unavailable"
            )
        if (
            not isinstance(generation, str)
            or generation != _capture_generation(self._active_generation_provider)
            or type(observation_count) is not int
            or observation_count < 0
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL software source status does not match the read"
            )
        status = provider(scope, generation, observation_count)
        if not isinstance(status, Mapping) or not status:
            raise InventoryQueryUnavailableError(
                "Inventory SQL software source status is invalid"
            )
        return status

    def confirm_generation_visible(self) -> str:
        """Return the pinned generation after the independent visibility verifier accepts it."""
        generation = _capture_generation(self._active_generation_provider)
        self._require_visible_generation(generation)
        return generation

    def _require_visible_generation(self, generation: str) -> None:
        verifier = self._sql_generation_visibility_verifier
        if verifier is None or verifier(generation) is not True:
            raise InventoryQueryUnavailableError(
                "Inventory SQL generation visibility is not confirmed"
            )

    def _environment_in_python(self, scope: Scope, generation: str) -> bool:
        """True when this scope's environment must be matched in Python, not in SQL."""
        return not environment_pushdown(self._reader, generation, scope)

    def _base(
        self, scope: Scope, generation: str, *, scan: bool = False,
        sql_environment: bool = True,
    ) -> tuple[str, tuple[Any, ...]]:
        from .fabric_contracts import generation_qualified_inventory_contracts

        contracts = generation_qualified_inventory_contracts()
        schema = _identifier(getattr(getattr(self._reader, "endpoint", None), "schema", "dbo"))
        os_table = _identifier(contracts["inventory/os_observations"].table_name)
        resource_table = _identifier(contracts["inventory/resource_observations"].table_name)
        parameters: list[Any] = []

        def predicates(family: ObservationFamily) -> str:
            predicate = scope_predicate(scope, family, environment=sql_environment)
            parts = [f"[product_generation_id] COLLATE {_COLLATION} = ?", *predicate.conditions()]
            parameters.append(generation)
            parameters.extend(predicate.parameters)
            return " AND ".join(parts)

        # Resource-table rows (PaaS, and OS rows kept losslessly for scans) publish no
        # environment, so any dimension beyond subscription matches none of them.
        os_where = predicates("os")
        resource_where = predicates("paas")
        os_select = (
            "'os' AS [family], [resource_id], [machine_name] AS [resource_name], "
            "CASE WHEN [source_type] = 'arc' THEN 'microsoft.hybridcompute/machines' "
            "ELSE 'microsoft.compute/virtualmachines' END AS [resource_type], "
            "CAST(NULL AS VARCHAR(1)) AS [tenant_id], [subscription_id], [subscription_scope_key], "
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
            "[subscription_id], [subscription_scope_key], [resource_group], "
            "CAST(NULL AS VARCHAR(1)) AS [environment], "
            "[location], [sku], [tier], [runtime], [provisioning_state], [os_name], "
            "[os_version], [observed_at], [query_version], [tags_json], "
            "[provider_payload_json], [source_type] AS [ordering_source_type], "
            "'resource' AS [row_origin], [resource_payload_hash]"
        )
        def same_identity(column: str) -> str:
            left = f"[os].[{column}]"
            right = f"[resource].[{column}]"
            return (
                f"(DATALENGTH({left}) = DATALENGTH({right}) AND ("
                f"{left} COLLATE {_COLLATION} = {right} COLLATE {_COLLATION} OR ("
                f"{left} COLLATE {_COLLATION} NOT LIKE '%[^ -~]%' AND "
                f"{right} COLLATE {_COLLATION} NOT LIKE '%[^ -~]%' AND "
                f"LOWER({left} COLLATE {_COLLATION}) = "
                f"LOWER({right} COLLATE {_COLLATION}))))"
            )

        # Non-scan listings keep both OS machines and PaaS provider observations;
        # OS-family resource rows exist for lossless scans and are never listed twice.
        if scan:
            missing_resource = (
                "NOT EXISTS (SELECT 1 FROM [scoped_resource] AS [resource] WHERE "
                f"{same_identity('resource_id')} AND "
                f"[os].[subscription_scope_key] COLLATE {_COLLATION} = "
                f"[resource].[subscription_scope_key] COLLATE {_COLLATION})"
            )
            return (
                (
                    f"WITH [scoped_os] AS (SELECT {os_select} FROM {schema}.{os_table} "
                    f"WHERE {os_where}), [scoped_resource] AS (SELECT {resource_select} "
                    f"FROM {schema}.{resource_table} AS [resource] WHERE {resource_where}), "
                    f"[scoped] AS (SELECT * FROM [scoped_resource] UNION ALL SELECT * "
                    f"FROM [scoped_os] AS [os] WHERE {missing_resource})"
                ),
                tuple(parameters),
            )
        return (
            (
                f"WITH [scoped_os] AS (SELECT {os_select} FROM {schema}.{os_table} "
                f"WHERE {os_where}), [scoped] AS (SELECT * FROM [scoped_os] "
                f"UNION ALL SELECT {resource_select} FROM {schema}.{resource_table} "
                f"AS [resource] WHERE {resource_where} "
                f"AND [family] COLLATE {_COLLATION} <> 'os')"
            ),
            tuple(parameters),
        )

    def _select_rows(
        self, scope: Scope, generation: str, filters: Mapping[str, str | None],
        offset: int, limit: int,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Return the exact filtered total and the ``limit + 1`` raw rows from ``offset``.

        SQL answers only what it provably computes as Python does: printable-ASCII
        text, binary equality and subscription keys. Anything else (a non-ASCII or
        space-padded request value, non-ASCII environment text, or stored text SQL
        would have to casefold) is read as a bounded superset and matched in Python.
        """
        if filters.get("resource_id") == "" or _scope_matches_nothing(scope):
            return 0, []
        if not self._text_exact_required(scope, generation, filters):
            try:
                return self._select_rows_sql(scope, generation, filters, offset, limit)
            except _TextNotExact:
                pass
        return self._select_rows_python(scope, generation, filters, offset, limit)

    def _text_exact_required(
        self, scope: Scope, generation: str, filters: Mapping[str, str | None]
    ) -> bool:
        folded = (
            filters.get("resource_type"), filters.get("resource_group"),
            filters.get("query"), filters.get("resource_id"),
        )
        exact = (
            filters.get("resource_type_exact"), filters.get("sku"), filters.get("tier"),
            filters.get("os_name_exact"), filters.get("os_version_exact"),
        )
        return (
            any(value and not sql_text_safe(value) for value in folded)
            or any(value is not None and value != value.rstrip(" ") for value in exact)
            or self._environment_in_python(scope, generation)
        )

    def _select_rows_sql(
        self, scope: Scope, generation: str, filters: Mapping[str, str | None],
        offset: int, limit: int,
    ) -> tuple[int, list[dict[str, Any]]]:
        base, bound = self._base(scope, generation)
        conditions: list[str] = []
        parameters = list(bound)
        # Columns Python compares by casefolded equality or substring, or by exact
        # equality; the count reports -1 when stored text there is one SQL cannot mirror.
        casefolded: list[str] = []
        contains: list[str] = []
        exact: list[str] = []
        if filters.get("family"):
            conditions.append(f"[family] COLLATE {_COLLATION} = ?")
            parameters.append(filters["family"])
        if filters.get("resource_type"):
            conditions.append(f"LOWER([resource_type] COLLATE {_COLLATION}) = ?")
            parameters.append(filters["resource_type"].casefold())
            casefolded.append("resource_type")
        if filters.get("resource_type_exact") is not None:
            conditions.append(f"[resource_type] COLLATE {_COLLATION} = ?")
            parameters.append(filters["resource_type_exact"])
            exact.append("resource_type")
        if filters.get("resource_id") is not None:
            conditions.append(f"LOWER([resource_id] COLLATE {_COLLATION}) = ?")
            parameters.append(filters["resource_id"].casefold())
            casefolded.append("resource_id")
        for column in ("sku", "tier"):
            if filters.get(column) is not None:
                conditions.append(
                    f"COALESCE(NULLIF([{column}], ''), 'Unknown') COLLATE {_COLLATION} = ?"
                )
                parameters.append(filters[column])
                exact.append(column)
        for name, column in (("os_name_exact", "os_name"), ("os_version_exact", "os_version")):
            if filters.get(name) is not None:
                conditions.append(f"[{column}] COLLATE {_COLLATION} = ?")
                parameters.append(filters[name])
                exact.append(column)
        if filters.get("resource_group"):
            conditions.append(f"LOWER([resource_group] COLLATE {_COLLATION}) = ?")
            parameters.append(filters["resource_group"].casefold())
            casefolded.append("resource_group")
        if filters.get("query"):
            matches = " OR ".join(
                f"CHARINDEX(?, LOWER([{column}] COLLATE {_COLLATION})) > 0"
                for column in _QUERY_COLUMNS
            )
            conditions.append(f"({matches})")
            parameters.extend(filters["query"].casefold() for _ in _QUERY_COLUMNS)
            contains.extend(_QUERY_COLUMNS)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        unsafe = [
            *(
                f"[{column}] COLLATE {_COLLATION} LIKE '%[^ -~]%' OR [{column}] LIKE '% '"
                for column in dict.fromkeys(casefolded)
            ),
            *(
                f"[{column}] COLLATE {_COLLATION} LIKE '%[^ -~]%'"
                for column in dict.fromkeys(contains)
            ),
            *(f"[{column}] LIKE '% '" for column in dict.fromkeys(exact)),
        ]
        count_expression = (
            f"CASE WHEN EXISTS (SELECT 1 FROM [scoped] WHERE {' OR '.join(unsafe)}) "
            "THEN CAST(-1 AS BIGINT) ELSE COUNT_BIG(*) END"
            if unsafe else "COUNT_BIG(*)"
        )
        count = self._query(
            "count",
            f"{base} SELECT {count_expression} AS [total_count] FROM [scoped]{where}",
            tuple(parameters), max_rows=1,
        )
        if len(count) != 1 or "total_count" not in count[0]:
            raise InventoryQueryUnavailableError("Inventory SQL count is unavailable")
        total = count[0]["total_count"]
        if total == -1 and unsafe:
            raise _TextNotExact
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            raise InventoryQueryUnavailableError("Inventory SQL count is invalid")
        projection = ", ".join(f"[{field}]" for field in _SQL_FIELDS)
        rows = self._query(
            "page",
            f"{base} SELECT {projection} FROM [scoped]{where} ORDER BY {_LISTING_ORDER} "
            "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY",
            (*parameters, offset, limit + 1), max_rows=limit + 1,
        )
        return total, rows

    def _select_rows_python(
        self, scope: Scope, generation: str, filters: Mapping[str, str | None],
        offset: int, limit: int,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Filter a bounded, subscription-narrowed superset with the in-memory matching."""
        total, window = 0, []
        previous: tuple[str, str] | None = None
        for row in self._read_scoped(scope, generation, _SQL_FIELDS):
            order = (str(row.get("family") or ""), str(row.get("resource_id") or ""))
            if previous is not None and order < previous:
                raise InventoryQueryUnavailableError(
                    "Inventory SQL listing order differs from the in-memory order"
                )
            previous = order
            if not _row_matches_filters(row, filters):
                continue
            if offset <= total <= offset + limit:
                window.append(row)
            total += 1
        return total, window

    def _read_scoped(
        self, scope: Scope, generation: str, fields: Sequence[str], *, scan: bool = False,
        batch_size: int = 2_000, max_rows: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream every listing row of a generation, narrowed by SQL to the scope's superset.

        Rows arrive in listing order and are counted before being read, so a scope
        above ``_MAX_SCAN_ROWS`` fails closed. When the environment cannot be compared
        in SQL its clause is omitted and each row is matched here by ``scope_row_matches``.
        Nothing here casefolds or strips in SQL.
        """
        if _scope_matches_nothing(scope):
            return
        environment_in_python = self._environment_in_python(scope, generation)
        base, parameters = self._base(
            scope, generation, scan=scan, sql_environment=not environment_in_python
        )
        wanted = dict.fromkeys((*fields, "subscription_id", "environment", "row_origin"))
        projection = ", ".join(f"[{field}]" for field in wanted)
        order = _SCAN_ORDER if scan else _LISTING_ORDER
        count = self._query(
            "count", f"{base} SELECT COUNT_BIG(*) AS [total_count] FROM [scoped]",
            parameters, max_rows=1,
        )
        total = count[0].get("total_count") if len(count) == 1 else None
        if type(total) is not int or total < 0:
            raise InventoryQueryUnavailableError("Inventory SQL count is invalid")
        if total > (max_rows if max_rows is not None else _MAX_SCAN_ROWS):
            raise InventoryQueryUnavailableError("Inventory SQL scan exceeds its row bound")
        offset = 0
        while offset < total:
            page = self._query(
                "scan",
                f"{base} SELECT {projection} FROM [scoped] ORDER BY {order} "
                "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY",
                (*parameters, offset, batch_size), max_rows=batch_size,
            )
            if len(page) != min(batch_size, total - offset):
                raise InventoryQueryUnavailableError(
                    "Inventory SQL scan does not match the captured count"
                )
            offset += len(page)
            for row in page:
                if not environment_in_python or scope_row_matches(scope, row):
                    yield row

    def list_resources(
        self, scope: Scope, *, family: str | None = None,
        resource_type: str | None = None, resource_type_exact: str | None = None,
        resource_id: str | None = None, sku: str | None = None, tier: str | None = None,
        os_name_exact: str | None = None, os_version_exact: str | None = None,
        query: str | None = None, resource_group: str | None = None,
        offset: int = 0, limit: int = 100,
    ) -> InventoryResourcePage:
        """Return a scoped exact count and at most ``limit`` projected rows."""
        _require_scope(scope)
        _validate_page(offset, limit)
        for value in (
            family, resource_type, resource_type_exact, resource_id, sku, tier,
            os_name_exact, os_version_exact, query, resource_group,
        ):
            if value is not None and not isinstance(value, str):
                raise TypeError("Inventory filters must be strings")
        generation = _capture_generation(self._active_generation_provider)
        total, rows = self._select_rows(
            scope, generation,
            {
                "family": family, "resource_type": resource_type,
                "resource_type_exact": resource_type_exact, "resource_id": resource_id,
                "sku": sku, "tier": tier, "os_name_exact": os_name_exact,
                "os_version_exact": os_version_exact, "query": query,
                "resource_group": resource_group,
            },
            offset, limit,
        )
        expected = min(limit + 1, max(0, total - offset))
        if len(rows) != expected:
            raise InventoryQueryUnavailableError(
                "Inventory SQL page does not match the captured count"
            )
        availability = (
            self._family_availability_provider(scope, generation)
            if self._family_availability_provider is not None else None
        )
        warnings: tuple[str, ...] = ()
        if availability is not None:
            from .registry import default_inventory_registry

            families = default_inventory_registry().families
            if not isinstance(availability, Mapping) or set(availability) != {
                family.family for family in families
            }:
                raise InventoryQueryUnavailableError("Inventory family availability is invalid")
            for spec in families:
                status = availability[spec.family]
                if (
                    not isinstance(status, Mapping)
                    or status.get("family") != spec.family
                    or status.get("logical_dataset") != spec.logical_dataset
                    or type(status.get("row_count")) is not int
                    or status["row_count"] < 0
                    or not isinstance(status.get("state"), str)
                    or not status["state"].strip()
                ):
                    raise InventoryQueryUnavailableError(
                        "Inventory family availability is invalid"
                    )
            from .group_projection import status_warnings

            warnings = tuple(status_warnings(dict(availability)))
        return InventoryResourcePage(
            resources=[_project(row, self._resource_payload_provider) for row in rows[:limit]],
            total=total,
            generation_id=generation,
            has_more=len(rows) > limit,
            family_availability=availability,
            warnings=warnings,
        )

    def resource_facets(self, scope: Scope) -> InventoryFacetsPage:
        """Count family, resource type and resource group over the whole scoped generation.

        Grouping is exact (binary collation, one round trip) while every grouped value is
        printable ASCII without trailing spaces. SQL ignores trailing spaces when
        grouping, so any other stored text, or an environment SQL cannot compare, is
        counted in Python over a bounded read instead of by SQL.
        """
        _require_scope(scope)
        generation = _capture_generation(self._active_generation_provider)
        if not _scope_matches_nothing(scope) and not self._environment_in_python(
            scope, generation
        ):
            try:
                return self._facets_sql(scope, generation)
            except _TextNotExact:
                pass
        rows = list(self._read_scoped(scope, generation, _FACET_COLUMNS))
        return InventoryFacetsPage(
            facets=facets_for_rows(rows), represented_count=len(rows),
            generation_id=generation,
        )

    def _facets_sql(self, scope: Scope, generation: str) -> InventoryFacetsPage:
        columns = _FACET_COLUMNS
        base, parameters = self._base(scope, generation)
        source = ", ".join(
            f"COALESCE([{column}], '') COLLATE {_COLLATION} AS [{column}]"
            for column in columns
        )
        branches = " UNION ALL ".join(
            f"SELECT '{column}' AS [facet], [{column}] AS [value], "
            "COUNT_BIG(*) AS [row_count], "
            f"MAX(CASE WHEN {_unsafe_text(column)} THEN 1 ELSE 0 END) AS [unsafe] "
            f"FROM [facet_source] GROUP BY [{column}]"
            for column in columns
        )
        rows = self._query(
            "facets",
            f"{base}, [facet_source] AS (SELECT {source} FROM [scoped]) {branches}",
            parameters, max_rows=_MAX_FACET_ROWS,
        )
        counts: dict[str, dict[str, int]] = {column: {} for column in columns}
        for row in rows:
            facet, value, count = row.get("facet"), row.get("value"), row.get("row_count")
            if (
                facet not in counts or not isinstance(value, str)
                or type(count) is not int or count < 1 or value in counts[facet]
            ):
                raise InventoryQueryUnavailableError("Inventory SQL facets are invalid")
            if row.get("unsafe"):
                raise _TextNotExact
            counts[facet][value] = count
        totals = {sum(values.values()) for values in counts.values()}
        if len(totals) != 1:
            raise InventoryQueryUnavailableError("Inventory SQL facet totals disagree")
        return InventoryFacetsPage(
            facets={
                column: [
                    {"value": value, "count": count}
                    for value, count in sorted(counts[column].items()) if value
                ]
                for column in columns
            },
            represented_count=totals.pop(),
            generation_id=generation,
        )

    def _paas_groups_sql(self, scope: Scope, generation: str) -> list[dict[str, Any]]:
        unsafe = " OR ".join(_unsafe_text(column) for column in ("resource_type", "sku", "tier"))
        base, bound = self._base(scope, generation)
        rows = self._query(
            "paas_groups",
            f"{base}, [paas] AS (SELECT [resource_type] COLLATE {_COLLATION} AS [resource_type], "
            f"[sku] COLLATE {_COLLATION} AS [sku], [tier] COLLATE {_COLLATION} AS [tier], "
            f"[resource_id] COLLATE {_COLLATION} AS [resource_id] FROM [scoped] "
            f"WHERE [family] COLLATE {_COLLATION} = ?) "
            "SELECT [resource_type], [sku], [tier], COUNT_BIG(*) AS [row_count], "
            f"MIN(LOWER([resource_id])) AS [first_id], "
            f"MAX(CASE WHEN {_unsafe_text('resource_id', padding=False)} THEN 1 ELSE 0 END) "
            "AS [id_unsafe], "
            f"MAX(CASE WHEN {unsafe} THEN 1 ELSE 0 END) AS [unsafe] "
            "FROM [paas] GROUP BY [resource_type], [sku], [tier]",
            (*bound, "paas"), max_rows=_MAX_GROUP_ROWS,
        )
        merged: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            resource_type, count = row.get("resource_type"), row.get("row_count")
            sku, tier = row.get("sku"), row.get("tier")
            if (
                not isinstance(resource_type, str) or type(count) is not int or count < 1
                or not isinstance(row.get("first_id"), str)
                or any(value is not None and not isinstance(value, str) for value in (sku, tier))
            ):
                raise InventoryQueryUnavailableError("Inventory SQL PaaS group is invalid")
            if row.get("unsafe"):
                raise _TextNotExact
            key = f"{resource_type.replace('/', ':')}|{sku or 'Unknown'}|{tier or 'Unknown'}"
            merged.setdefault(key, []).append(row)
        # The in-memory service takes a group's descriptive fields from its first row
        # by casefolded resource id and orders keys by casefold with first-seen ties;
        # SQL LOWER only mirrors that for ASCII identities.
        folded: dict[str, int] = {}
        for key in merged:
            folded[key.casefold()] = folded.get(key.casefold(), 0) + 1
        groups: list[tuple[str, str, dict[str, Any]]] = []
        for key, parts in merged.items():
            first = min(parts, key=lambda part: part["first_id"])
            if (len(parts) > 1 or folded[key.casefold()] > 1) and any(
                part.get("id_unsafe") for part in parts
            ):
                raise _TextNotExact
            groups.append((key, first["first_id"], {
                "key": key,
                "resource_type": first["resource_type"],
                "sku": first["sku"] or "",
                "tier": first["tier"] or "",
                "resource_count": sum(part["row_count"] for part in parts),
            }))
        groups.sort(key=lambda item: (item[0].casefold(), item[1]))
        return [group for _key, _first, group in groups]

    def _paas_groups_python(self, scope: Scope, generation: str) -> list[dict[str, Any]]:
        """Group a bounded read with the in-memory service's own grouping and ordering."""
        from .group_projection import paas_group_dicts
        from .models import _text

        rows = [
            row for row in self._read_scoped(
                scope, generation, ("family", "resource_id", "resource_type", "sku", "tier")
            )
            if row.get("family") == "paas"
        ]
        rows.sort(key=lambda row: _text(row.get("resource_id")).casefold())
        return paas_group_dicts(
            _PaasRow(
                _text(row.get("resource_type")).casefold(), _text(row.get("sku")),
                _text(row.get("tier")),
            )
            for row in rows
        )

    def list_paas_groups(
        self, scope: Scope, *, offset: int = 0, limit: int | None = None,
        query: str = "", filters: Mapping[str, str] | None = None,
    ) -> InventoryPaasGroupPage:
        """Group scoped PaaS rows by resource type, SKU and tier with one aggregate query.

        The group page, facets and summary come from the service's own grouping
        code, so ordering, ``Unknown`` defaults and counts follow ``paas_collection``.
        ``query`` and ``filters`` are applied by that same code over the complete
        unfiltered groups (facets are computed before filtering); SQL never matches text.
        """
        from .group_projection import group_page as _group_page

        _require_scope(scope)
        if limit is None:
            if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
                raise ValueError("offset must be a nonnegative integer")
        else:
            _validate_page(offset, limit)
        generation = _capture_generation(self._active_generation_provider)
        if scope_predicate(scope, "paas").never:
            ordered: list[dict[str, Any]] = []
        else:
            try:
                ordered = self._paas_groups_sql(scope, generation)
            except _TextNotExact:
                ordered = self._paas_groups_python(scope, generation)
        page = _group_page(
            ordered, offset, limit, query, dict(filters or {}),
            ("provider", "resource_type", "sku_tier"), ("resource_type", "sku", "tier"),
        )
        return InventoryPaasGroupPage(
            data=page["data"], total=page["total"],
            row_count=sum(group["resource_count"] for group in ordered),
            generation_id=generation,
        )

    def list_os_groups(self, scope: Scope) -> InventoryOsGroupPage:
        """Group scoped OS machines by name and version with one aggregate query.

        Keys follow ``group_key`` exactly. Lifecycle depends only on a group's
        name and version, so no per-machine row is read. SQL ignores trailing
        spaces when grouping and only ASCII is safe to mirror, so a padded or
        non-ASCII name or version, or an environment SQL cannot compare, is grouped in
        Python over a bounded read of the scope's machines instead.
        """
        _require_scope(scope)
        generation = _capture_generation(self._active_generation_provider)
        identities: list[tuple[str, str, int, str]]
        if scope_predicate(scope, "os").never:
            identities = []
        else:
            try:
                if self._environment_in_python(scope, generation):
                    raise _TextNotExact
                identities = self._os_identities_sql(scope, generation)
            except _TextNotExact:
                identities = self._os_identities_python(scope, generation)
        merged: dict[tuple[str, str], dict[str, Any]] = {}
        for name, version, count, latest in identities:
            existing = merged.get((name, version))
            if existing is None:
                merged[(name, version)] = {
                    "os_name": name, "os_version": version,
                    "machine_count": count, "observed_at": latest,
                }
            else:
                existing["machine_count"] += count
                existing["observed_at"] = max(existing["observed_at"], latest)
        from .models import group_key

        groups: dict[str, dict[str, Any]] = {}
        for group in merged.values():
            key = group_key(group["os_name"], group["os_version"])
            if key in groups:
                raise InventoryQueryUnavailableError(
                    "Inventory SQL OS group key is ambiguous"
                )
            groups[key] = {"key": key, **group}
        return InventoryOsGroupPage(
            groups=sorted(groups.values(), key=lambda group: group["key"]),
            generation_id=generation,
        )

    def _os_identities_sql(
        self, scope: Scope, generation: str
    ) -> list[tuple[str, str, int, str]]:
        unsafe = " OR ".join(
            f"{_unsafe_text(column)} OR [{column}] LIKE ' %'"
            for column in ("os_name", "os_version")
        )
        base, bound = self._base(scope, generation)
        rows = self._query(
            "os_groups",
            f"{base}, [os] AS (SELECT [os_name] COLLATE {_COLLATION} AS [os_name], "
            f"[os_version] COLLATE {_COLLATION} AS [os_version], "
            f"[observed_at] COLLATE {_COLLATION} AS [observed_at] FROM [scoped] "
            f"WHERE [family] COLLATE {_COLLATION} = ?) "
            "SELECT [os_name], [os_version], COUNT_BIG(*) AS [row_count], "
            "MAX([observed_at]) AS [latest_observed_at], "
            f"MAX(CASE WHEN {unsafe} THEN 1 ELSE 0 END) AS [unsafe] "
            "FROM [os] GROUP BY [os_name], [os_version]",
            (*bound, "os"), max_rows=_MAX_GROUP_ROWS,
        )
        identities: list[tuple[str, str, int, str]] = []
        for row in rows:
            name, version = row.get("os_name"), row.get("os_version")
            count, latest = row.get("row_count"), row.get("latest_observed_at")
            if (
                any(value is not None and not isinstance(value, str) for value in (name, version))
                or type(count) is not int or count < 1
                or not isinstance(latest, str)
            ):
                raise InventoryQueryUnavailableError("Inventory SQL OS group is invalid")
            if row.get("unsafe"):
                raise _TextNotExact
            identities.append((name or "Unknown OS", version or "Unknown", count, latest))
        return identities

    def _os_identities_python(
        self, scope: Scope, generation: str
    ) -> list[tuple[str, str, int, str]]:
        """One identity per machine, named exactly as ``group_key`` names the group."""
        from .models import _text

        return [
            (
                _text(row.get("os_name"), "Unknown OS"), _text(row.get("os_version"), "Unknown"),
                1, str(row.get("observed_at") or ""),
            )
            for row in self._read_scoped(
                scope, generation, ("family", "os_name", "os_version", "observed_at")
            )
            if row.get("row_origin") == "os"
        ]

    def list_os_narrative_groups(self, scope: Scope) -> InventoryOsNarrativePage:
        """Count scoped OS machines by identity, source type and review flag in one query.

        Narration needs each group's source types and stored review flag, which the
        listing projection does not carry, so this reads the OS product table
        directly under the same generation and subscription predicate. Padded or
        non-ASCII identities fail closed because SQL grouping cannot mirror them.
        """
        _require_scope(scope)
        generation = _capture_generation(self._active_generation_provider)
        if scope_predicate(scope, "os").never:
            groups: list[dict[str, Any]] = []
        else:
            try:
                if self._environment_in_python(scope, generation):
                    raise _TextNotExact
                groups = self._os_narrative_sql(scope, generation)
            except _TextNotExact:
                groups = self._os_narrative_python(scope, generation)
        return InventoryOsNarrativePage(groups=groups, generation_id=generation)

    def _os_narrative_sql(self, scope: Scope, generation: str) -> list[dict[str, Any]]:
        contract = generation_qualified_inventory_contracts()["inventory/os_observations"]
        table = (
            f"{_identifier(getattr(getattr(self._reader, 'endpoint', None), 'schema', 'dbo'))}."
            f"{_identifier(contract.table_name)}"
        )
        predicate = scope_predicate(scope, "os")
        parameters: list[Any] = [generation, *predicate.parameters]
        conditions = [f"[product_generation_id] COLLATE {_COLLATION} = ?", *predicate.conditions()]
        unsafe = " OR ".join(
            f"{_unsafe_text(column)} OR [{column}] LIKE ' %'"
            for column in ("os_name", "os_version")
        )
        rows = self._query(
            "os_narrative_groups",
            f"SELECT [os_name] COLLATE {_COLLATION} AS [os_name], "
            f"[os_version] COLLATE {_COLLATION} AS [os_version], "
            f"[source_type] COLLATE {_COLLATION} AS [source_type], "
            "CASE WHEN [review_required] = 1 THEN 1 ELSE 0 END AS [review], "
            "COUNT_BIG(*) AS [row_count], "
            f"MAX(CASE WHEN {unsafe} THEN 1 ELSE 0 END) AS [unsafe] "
            f"FROM {table} WHERE {' AND '.join(conditions)} "
            f"GROUP BY [os_name] COLLATE {_COLLATION}, [os_version] COLLATE {_COLLATION}, "
            f"[source_type] COLLATE {_COLLATION}, "
            "CASE WHEN [review_required] = 1 THEN 1 ELSE 0 END",
            tuple(parameters), max_rows=_MAX_GROUP_ROWS,
        )
        groups: list[dict[str, Any]] = []
        for row in rows:
            name, version = row.get("os_name"), row.get("os_version")
            source_type, count = row.get("source_type"), row.get("row_count")
            if (
                any(value is not None and not isinstance(value, str) for value in (name, version))
                or not isinstance(source_type, str) or not source_type
                or type(count) is not int or count < 1 or row.get("review") not in (0, 1)
            ):
                raise InventoryQueryUnavailableError("Inventory SQL OS narrative group is invalid")
            if row.get("unsafe"):
                raise _TextNotExact
            groups.append({
                "os_name": name or "Unknown OS", "os_version": version or "Unknown",
                "source_type": source_type, "review_required": bool(row["review"]),
                "machine_count": count,
            })
        return groups

    def _os_narrative_python(self, scope: Scope, generation: str) -> list[dict[str, Any]]:
        """Count machines by identity, source type and review flag over a bounded table read."""
        from .models import _text

        counts: dict[tuple[str, str, str, bool], int] = {}
        for row in read_scoped_table(
            self._reader, generation, scope, "os",
            ("os_name", "os_version", "source_type", "review_required"),
        ):
            source_type = row.get("source_type")
            if not isinstance(source_type, str) or not source_type:
                raise InventoryQueryUnavailableError("Inventory SQL OS narrative group is invalid")
            identity = (
                _text(row.get("os_name"), "Unknown OS"), _text(row.get("os_version"), "Unknown"),
                source_type, row.get("review_required") == 1,
            )
            counts[identity] = counts.get(identity, 0) + 1
        return [
            {
                "os_name": name, "os_version": version, "source_type": source_type,
                "review_required": review, "machine_count": count,
            }
            for (name, version, source_type, review), count in counts.items()
        ]

    @property
    def sql_reader(self) -> Any:
        """The bound SQL reader, for aggregate readers that share this adapter's endpoint."""
        return self._reader

    def os_machine_rows(self, listing: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Full published OS rows for a listing page, in the page's order, failing closed.

        The listing projection omits the image, status and review columns a group
        detail carries. They are read by exact identity (resource id and source type)
        from the same pinned generation; SQL ignores trailing spaces when comparing,
        so every candidate is matched again on its exact text and each listed row must
        resolve to exactly one published row.
        """
        generation = _capture_generation(self._active_generation_provider)
        wanted = [(str(row.get("resource_id") or ""), str(row.get("source_type") or "")) for row in listing]
        if not wanted:
            return []
        contract = generation_qualified_inventory_contracts()["inventory/os_observations"]
        table = (
            f"{_identifier(getattr(getattr(self._reader, 'endpoint', None), 'schema', None) or 'dbo')}."
            f"{_identifier(contract.table_name)}"
        )
        projection = ", ".join(
            "CASE WHEN [review_required] = 1 THEN 1 ELSE 0 END AS [review_required]"
            if column == "review_required" else f"[{column}]"
            for column in _OS_MACHINE_COLUMNS
        )
        found: dict[tuple[str, str], dict[str, Any]] = {}
        identities = sorted({resource_id for resource_id, _ in wanted})
        for start in range(0, len(identities), _MACHINE_ID_CHUNK):
            chunk = identities[start : start + _MACHINE_ID_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            rows = self._query(
                "os_machines",
                f"SELECT {projection} FROM {table} WHERE "
                f"[product_generation_id] COLLATE {_COLLATION} = ? AND "
                f"[resource_id] COLLATE {_COLLATION} IN ({placeholders})",
                (generation, *chunk), max_rows=len(chunk) * 8,
            )
            for row in rows:
                key = (str(row.get("resource_id") or ""), str(row.get("source_type") or ""))
                if key in found:
                    raise InventoryQueryUnavailableError("Inventory SQL OS identity is ambiguous")
                found[key] = {**row, "review_required": row.get("review_required") == 1}
        if any(key not in found for key in wanted):
            raise InventoryQueryUnavailableError("Inventory SQL OS machine row is missing")
        return [found[key] for key in wanted]

    def list_software_groups(
        self, scope: Scope, *, offset: int = 0, limit: int = 100
    ) -> InventorySoftwareGroupPage:
        """Group bounded, scoped software rows with the legacy collection semantics."""
        from .fabric_contracts import generation_qualified_inventory_contracts
        from .group_projection import make_software_group as _make_software_group
        from .models import SoftwareObservation

        _require_scope(scope)
        _validate_page(offset, limit)
        generation = _capture_generation(self._active_generation_provider)
        self._require_visible_generation(generation)
        contracts = generation_qualified_inventory_contracts()
        schema = _identifier(
            getattr(getattr(self._reader, "endpoint", None), "schema", "dbo")
        )
        table = _identifier(contracts["inventory/software_observations"].table_name)
        predicate = scope_predicate(scope, "software")
        conditions = [f"[product_generation_id] COLLATE {_COLLATION} = ?", *predicate.conditions()]
        parameters: list[Any] = [generation, *predicate.parameters]
        where = " AND ".join(conditions)
        if predicate.never:
            total_rows, rows = 0, []
        elif self._environment_in_python(scope, generation):
            rows = read_scoped_table(
                self._reader, generation, scope, "software",
                (
                    "software_name", "software_version", "source_type", "join_status",
                    "publisher", "resource_id", "source_computer_id",
                ),
                max_rows=_MAX_SOFTWARE_ROWS,
            )
            rows.sort(key=lambda row: (
                str(row.get("resource_id") or ""), str(row.get("source_computer_id") or "")
            ))
            total_rows = len(rows)
        else:
            count = self._query(
                "count",
                f"SELECT COUNT_BIG(*) AS [total_count] FROM {schema}.{table} "
                f"WHERE {where}",
                tuple(parameters),
                max_rows=1,
            )
            if len(count) != 1 or type(count[0].get("total_count")) is not int:
                raise InventoryQueryUnavailableError("Inventory SQL software count is invalid")
            total_rows = count[0]["total_count"]
            if total_rows < 0 or total_rows > _MAX_SOFTWARE_ROWS:
                raise InventoryQueryUnavailableError(
                    "Inventory SQL software collection exceeds its complete-read bound"
                )
            projection = ", ".join(
                f"[{field}]"
                for field in (
                    "software_name",
                    "software_version",
                    "source_type",
                    "join_status",
                    "publisher",
                )
            )
            rows = self._query(
                "page",
                f"SELECT {projection} FROM {schema}.{table} WHERE {where} "
                "ORDER BY [resource_id] COLLATE "
                f"{_COLLATION}, [source_computer_id] COLLATE {_COLLATION} "
                "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY",
                (*parameters, 0, _MAX_SOFTWARE_ROWS + 1),
                max_rows=_MAX_SOFTWARE_ROWS + 1,
            )
        if len(rows) != total_rows:
            raise InventoryQueryUnavailableError(
                "Inventory SQL software rows do not match the captured count"
            )
        if _capture_generation(self._active_generation_provider) != generation:
            raise InventoryQueryUnavailableError(
                "Inventory SQL generation changed during software collection"
            )
        self._require_visible_generation(generation)
        try:
            observations = [
                SoftwareObservation.from_mapping(row)
                for row in rows
            ]
        except (TypeError, ValueError) as exc:
            raise InventoryQueryUnavailableError(
                "Inventory SQL software observation is invalid"
            ) from exc
        grouped: dict[str, list[SoftwareObservation]] = {}
        for observation in observations:
            key = f"{observation.software_name}|{observation.software_version}"
            grouped.setdefault(key, []).append(observation)
        groups = [
            _make_software_group(key, items).to_dict()
            for key, items in sorted(
                grouped.items(), key=lambda pair: pair[0].casefold()
            )
        ]
        return InventorySoftwareGroupPage(
            groups=groups[offset : offset + limit],
            total=len(groups),
            generation_id=generation,
            observation_count=total_rows,
        )

    def scan_resources(
        self, scope: Scope, *, batch_size: int = 500, max_rows: int = _MAX_SCAN_ROWS,
    ) -> Iterator[InventoryScanBatch]:
        """Scan the complete scoped generation in deterministic bounded batches.

        A scope above ``max_rows`` fails closed before any row is read.

        The provider is read once before returning the iterator. The independent
        verifier must confirm complete SQL visibility before scanning and again
        before emitting the completion marker. Retention is required throughout.
        Provider rows take precedence; unmatched OS rows remain visibly incomplete.
        """
        _require_scope(scope)
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or not 1 <= batch_size <= 512:
            raise ValueError("batch_size must be between 1 and 512")
        if isinstance(max_rows, bool) or not isinstance(max_rows, int) or not 1 <= max_rows <= _MAX_SCAN_ROWS:
            raise ValueError(f"max_rows must be between 1 and {_MAX_SCAN_ROWS}")
        return self._scan(scope, batch_size, listing=False, max_rows=max_rows)

    def scan_listing(
        self, scope: Scope, *, batch_size: int = 2_000, max_rows: int = _MAX_SCAN_ROWS,
    ) -> Iterator[InventoryScanBatch]:
        """Scan every row the paged listing would return, from one pinned generation.

        Rows, order and projection equal ``list_resources`` pages; the scan adds the
        same single-generation, count-checked and visibility-verified guarantees as
        ``scan_resources``. A scope above ``max_rows`` fails closed before any row is read.
        """
        _require_scope(scope)
        for name, value, upper in (("batch_size", batch_size, 10_000), ("max_rows", max_rows, _MAX_SCAN_ROWS)):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= upper:
                raise ValueError(f"{name} must be between 1 and {upper}")
        return self._scan(scope, batch_size, listing=True, max_rows=max_rows)

    def _scan(
        self, scope: Scope, batch_size: int, *, listing: bool, max_rows: int,
    ) -> Iterator[InventoryScanBatch]:
        captured_scope = Scope.from_mapping(scope.to_dict())
        generation = _capture_generation(self._active_generation_provider)
        self._require_visible_generation(generation)
        if _scope_matches_nothing(captured_scope):
            def empty_batch() -> Iterator[InventoryScanBatch]:
                self._require_visible_generation(generation)
                yield InventoryScanBatch(
                    resources=[], generation_id=generation, total=0, complete=True
                )

            return empty_batch()
        if self._environment_in_python(captured_scope, generation):
            return self._scan_python(captured_scope, generation, batch_size, listing, max_rows)
        base, parameters = self._base(captured_scope, generation, scan=not listing)
        projection = ", ".join(f"[{field}]" for field in _SQL_FIELDS)
        order = _LISTING_ORDER if listing else _SCAN_ORDER
        sql = (
            f"{base} SELECT {projection} FROM [scoped] ORDER BY {order} "
            "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY"
        )

        def batches() -> Iterator[InventoryScanBatch]:
            count = self._query(
                "count",
                f"{base} SELECT COUNT_BIG(*) AS [total_count] FROM [scoped]",
                parameters, max_rows=1,
            )
            if len(count) != 1 or "total_count" not in count[0]:
                raise InventoryQueryUnavailableError("Inventory SQL count is unavailable")
            total = count[0]["total_count"]
            if isinstance(total, bool) or not isinstance(total, int) or total < 0:
                raise InventoryQueryUnavailableError("Inventory SQL count is invalid")
            if total > max_rows:
                raise InventoryQueryUnavailableError("Inventory SQL scan exceeds its row bound")
            offset = 0
            while True:
                rows = self._query(
                    "scan",
                    sql, (*parameters, offset, batch_size + 1), max_rows=batch_size + 1,
                )
                expected = min(batch_size + 1, total - offset)
                if len(rows) != expected:
                    raise InventoryQueryUnavailableError(
                        "Inventory SQL scan does not match the captured count"
                    )
                page = rows[:batch_size]
                complete = offset + len(page) == total
                if complete:
                    self._require_visible_generation(generation)
                yield InventoryScanBatch(
                    resources=[
                        _project(row, self._resource_payload_provider, scan=not listing)
                        for row in page
                    ],
                    generation_id=generation,
                    total=total,
                    complete=complete,
                )
                if complete:
                    return
                offset += len(page)

        return batches()

    def _scan_python(
        self, scope: Scope, generation: str, batch_size: int, listing: bool, max_rows: int,
    ) -> Iterator[InventoryScanBatch]:
        """Scan a scope whose environment SQL cannot compare: match it in Python, then batch."""

        def batches() -> Iterator[InventoryScanBatch]:
            rows = list(self._read_scoped(
                scope, generation, _SQL_FIELDS, scan=not listing, max_rows=max_rows
            ))
            total = len(rows)
            for offset in range(0, max(total, 1), batch_size):
                page = rows[offset : offset + batch_size]
                complete = offset + len(page) >= total
                if complete:
                    self._require_visible_generation(generation)
                yield InventoryScanBatch(
                    resources=[
                        _project(row, self._resource_payload_provider, scan=not listing)
                        for row in page
                    ],
                    generation_id=generation, total=total, complete=complete,
                )

        return batches()

    def list_containment(self, scope: Scope) -> list[dict[str, Any]]:
        """Read distinct, scoped containment keys from one visible generation.

        SQL returns the distinct (subscription, resource group) pairs and Python derives
        the keys. When two pairs would share a casefolded key, which spelling represents
        it depends on row order, so the pairs are read in the in-memory service's order
        instead; that read is also how an environment SQL cannot compare is matched.
        """
        _require_scope(scope)
        generation = _capture_generation(self._active_generation_provider)
        self._require_visible_generation(generation)
        if _scope_matches_nothing(scope):
            return _containment_rows(iter(()))
        pairs: list[Mapping[str, Any]] | None = None
        if not self._environment_in_python(scope, generation):
            pairs = self._distinct_containers(scope, generation)
            if _containment_ambiguous(pairs):
                pairs = None
        if pairs is None:
            pairs = list(self._read_scoped(
                scope, generation, ("family", "resource_id", "subscription_id", "resource_group")
            ))
        result = _containment_rows(iter(pairs))
        self._require_visible_generation(generation)
        return result

    def _distinct_containers(self, scope: Scope, generation: str) -> list[Mapping[str, Any]]:
        base, parameters = self._base(scope, generation)
        sql = (
            f"{base}, [containers] AS (SELECT DISTINCT "
            f"[subscription_id] COLLATE {_COLLATION} AS [subscription_id], "
            f"[resource_group] COLLATE {_COLLATION} AS [resource_group] FROM [scoped]) "
            "SELECT [subscription_id], [resource_group] FROM [containers] "
            f"ORDER BY [subscription_id] COLLATE {_COLLATION}, "
            f"[resource_group] COLLATE {_COLLATION} "
            "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY"
        )
        pairs: list[Mapping[str, Any]] = []
        offset, batch_size = 0, 500
        while True:
            page = self._query(
                "containment", sql, (*parameters, offset, batch_size + 1),
                max_rows=batch_size + 1,
            )
            pairs.extend(page[:batch_size])
            if len(page) <= batch_size:
                return pairs
            offset += batch_size

    def _lookup_sql(
        self, scope: Scope, generation: str, resource_id: str
    ) -> dict[str, Any] | None:
        """One round trip: the first casefold-equal identity, plus whether SQL can be trusted.

        The probe reports stored identities SQL cannot casefold (non-ASCII or padded) in
        the scope, so a missing or found row is only believed when there are none.
        """
        base, parameters = self._base(scope, generation)
        projection = ", ".join(f"[scoped].[{field}]" for field in _SQL_FIELDS)
        unsafe = (
            f"[resource_id] COLLATE {_COLLATION} LIKE '%[^ -~]%' OR [resource_id] LIKE '% '"
        )
        rows = self._query(
            "lookup",
            f"{base}, [probe] AS (SELECT CASE WHEN EXISTS (SELECT 1 FROM [scoped] WHERE "
            f"{unsafe}) THEN 1 ELSE 0 END AS [text_unsafe]) "
            f"SELECT TOP (1) {projection}, [probe].[text_unsafe] AS [text_unsafe] FROM [probe] "
            f"LEFT JOIN [scoped] ON LOWER([scoped].[resource_id] COLLATE {_COLLATION}) = ? "
            f"ORDER BY [scoped].[family] COLLATE {_COLLATION}, "
            f"[scoped].[resource_id] COLLATE {_COLLATION}, "
            f"[scoped].[ordering_source_type] COLLATE {_COLLATION}, "
            f"[scoped].[row_origin] COLLATE {_COLLATION}",
            (*parameters, resource_id.casefold()), max_rows=1,
        )
        if len(rows) != 1 or rows[0].get("text_unsafe") not in (0, 1):
            raise InventoryQueryUnavailableError("Inventory SQL lookup is invalid")
        if rows[0]["text_unsafe"]:
            raise _TextNotExact
        return rows[0] if rows[0].get("resource_id") is not None else None

    def get_resource(self, scope: Scope, resource_id: str) -> dict[str, Any] | None:
        """Return a scoped resource and containment, or ``None`` if not found."""
        _require_scope(scope)
        if not isinstance(resource_id, str):
            raise TypeError("resource_id must be a string")
        if not resource_id:
            return None
        generation = _capture_generation(self._active_generation_provider)
        if _scope_matches_nothing(scope):
            return None
        filters = {"resource_id": resource_id}
        row: dict[str, Any] | None = None
        if not self._text_exact_required(scope, generation, filters):
            try:
                row = self._lookup_sql(scope, generation, resource_id)
            except _TextNotExact:
                pass
            else:
                if row is None:
                    return None
        if row is None:
            _total, rows = self._select_rows_python(scope, generation, filters, 0, 1)
            row = rows[0] if rows else None
        if row is None or str(row.get("resource_id") or "").casefold() != resource_id.casefold():
            return None
        resource = _project(row, self._resource_payload_provider)
        subscription = str(resource.get("subscription_id") or "").strip()
        group = str(resource.get("resource_group") or "").strip()
        subscription_key = f"/subscriptions/{subscription}".casefold() if subscription else ""
        group_key = (
            f"{subscription_key}/resourcegroups/{group}".casefold()
            if subscription_key and group else ""
        )
        resource["containment"] = {
            "management_group_id": None,
            "subscription_id": subscription_key or None,
            "resource_group_id": group_key or None,
        }
        return resource

    def list_software(
        self, scope: Scope, *, name: str, version: str, offset: int = 0, limit: int = 100,
        mappings: Sequence[Any] = (),
    ) -> InventorySoftwarePage:
        """Read an exact software group, scoped and bounded before pagination.

        Any supplied mapping repository state is applied in SQL at group grain.
        """
        _require_scope(scope)
        _validate_page(offset, limit)
        if mappings:
            from .software_groups import list_software_with_mappings

            return list_software_with_mappings(
                self._reader, self.generation, scope, name=name, version=version,
                mappings=mappings, offset=offset, limit=limit,
            )
        if not all(isinstance(value, str) and value for value in (name, version)):
            raise InventoryQueryUnavailableError("SQL cannot represent this software group")
        contract = generation_qualified_inventory_contracts()["inventory/software_observations"]
        table = (
            f"{_identifier(self._reader.endpoint.schema or 'dbo')}."
            f"{_identifier(contract.table_name)}"
        )
        conditions = [f"[product_generation_id] COLLATE {_COLLATION} = ?"]
        parameters: list[Any] = [self.generation]
        predicate = scope_predicate(scope, "software")
        if predicate.never:
            return InventorySoftwarePage([], 0, self.generation)
        from .software_groups import list_software_exact

        if not environment_pushdown(self._reader, self.generation, scope) or any(
            value != value.rstrip(" ") for value in (name, version)
        ):
            return list_software_exact(
                self._reader, self.generation, scope, name=name, version=version,
                mappings=(), offset=offset, limit=limit,
            )
        conditions.extend(predicate.conditions())
        parameters.extend(predicate.parameters)
        conditions.extend((
            f"[software_name] COLLATE {_COLLATION} = ?",
            f"[software_version] COLLATE {_COLLATION} = ?",
        ))
        parameters.extend((name, version))
        where = " WHERE " + " AND ".join(conditions)
        from .software_groups import ORDERING_UNSAFE

        count = self._reader.query(
            f"SELECT COUNT_BIG(*) AS [total_count], {ORDERING_UNSAFE} AS [ordering_unsafe] "
            f"FROM {table}{where}",
            tuple(parameters), max_rows=1,
        )
        total = count[0].get("total_count") if len(count) == 1 else None
        if type(total) is not int or total < 0:
            raise InventoryQueryUnavailableError("Inventory SQL software count is invalid")
        if count[0].get("ordering_unsafe"):
            return list_software_exact(
                self._reader, self.generation, scope, name=name, version=version,
                mappings=(), offset=offset, limit=limit,
            )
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


from .local_query_adapter import (
    BoundedLocalInventoryQueryAdapter,
    InventoryFallbackIncompleteError,
)

__all__ = [
    "BoundedLocalInventoryQueryAdapter",
    "FabricSqlInventoryQueryAdapter",
    "InventoryFallbackIncompleteError",
    "InventoryQueryAdapter",
    "InventoryQueryUnavailableError",
    "InventoryResourcePage",
    "InventoryScanBatch",
    "InventoryShadowReport",
    "compare_inventory_readers",
]
