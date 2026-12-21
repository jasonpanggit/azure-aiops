"""Scale and scope contracts for the generation-pinned inventory query adapters.

The Fabric SQL adapter's real SQL runs against a 25,001-row, two-subscription,
two-generation SQLite product so a dropped predicate, ceiling or generation
qualifier changes the observable result, not only the generated text.
"""

from __future__ import annotations

from typing import Any

import pytest
from inventory_query_scenario import (
    ScriptedInventorySqlReader,
    SqlCall,
    SqliteInventorySqlReader,
    assert_same,
    expected_order,
    inventory_query_rows,
    inventory_service_payload,
)

from api.scope import Scope
from intelligence.inventory.local_query_adapter import (
    BoundedLocalInventoryQueryAdapter,
    InventoryFallbackIncompleteError,
)
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
)
from intelligence.inventory.registry import default_inventory_registry
from intelligence.inventory.service import InventoryService

ROWS = inventory_query_rows()
SUB_A = Scope.from_mapping({"subscription": ["sub-a"]})
SUB_B = Scope.from_mapping({"subscription": ["sub-b"]})
ALL = Scope.unrestricted()
FOREIGN_GENERATION_ROWS = [
    {**row, "resource_id": f"{row['resource_id']}-next", "ingestion_run_id": "source-generation-2"}
    for row in ROWS[:100]
]
COLLATION = "COLLATE Latin1_General_100_BIN2_UTF8"


class SpyReader:
    """Record each call and how many rows the transport actually returned."""

    def __init__(self, reader: SqliteInventorySqlReader) -> None:
        self.reader = reader
        self.endpoint = reader.endpoint
        self.calls: list[SqlCall] = []
        self.returned: list[int] = []

    def query(self, sql: str, parameters: tuple[Any, ...] = (), *, max_rows: int | None = None):
        self.calls.append(SqlCall(sql, tuple(parameters), max_rows))
        rows = self.reader.query(sql, parameters, max_rows=max_rows)
        self.returned.append(len(rows))
        return rows


@pytest.fixture(scope="module")
def paged_reader() -> SqliteInventorySqlReader:
    return SqliteInventorySqlReader({"gen-1": ROWS, "gen-2": FOREIGN_GENERATION_ROWS})


@pytest.fixture(scope="module")
def scan_reader() -> SqliteInventorySqlReader:
    # Provider rows exist for every family, as published for lossless scans.
    return SqliteInventorySqlReader(
        {"gen-1": ROWS, "gen-2": FOREIGN_GENERATION_ROWS}, os_table=False
    )


def _adapter(reader: Any, generation: str = "gen-1", **kwargs: Any) -> FabricSqlInventoryQueryAdapter:
    return FabricSqlInventoryQueryAdapter(
        reader=reader, generation=generation,
        sql_generation_visibility_verifier=lambda _generation: True, **kwargs,
    )


def _ids(rows: list[dict[str, Any]]) -> list[str]:
    return [row["resource_id"] for row in rows]


def _in(scope: Scope, rows: list[dict[str, Any]] = ROWS) -> list[dict[str, Any]]:
    return [row for row in rows if scope.matches({"subscription": row["subscription_id"]})]


@pytest.mark.parametrize(
    ("total", "pages", "first_emitted"),
    [
        (0, [[{"family": "os", "resource_id": "unexpected"}]], False),
        (1, [[]], False),
        (1, [[{"family": "os", "resource_id": "a"},
              {"family": "os", "resource_id": "b"}]], False),
        (3, [[{"family": "os", "resource_id": "a"},
              {"family": "os", "resource_id": "b"},
              {"family": "os", "resource_id": "c"}], []], True),
    ],
)
def test_scan_rejects_count_and_page_contradictions(total, pages, first_emitted):
    reader = ScriptedInventorySqlReader([[{"total_count": total}], *pages])
    adapter = _adapter(reader, generation="gen")
    scan = adapter.scan_resources(ALL, batch_size=2)
    if first_emitted:
        assert not next(scan).complete
    with pytest.raises(InventoryQueryUnavailableError, match="captured count"):
        list(scan)


@pytest.mark.parametrize(
    "count_row", [{}, {"total_count": None}, {"total_count": True}, {"total_count": -1}]
)
def test_scan_rejects_unusable_exact_counts(count_row):
    reader = ScriptedInventorySqlReader([[count_row]])
    adapter = _adapter(reader, generation="gen")
    with pytest.raises(InventoryQueryUnavailableError, match="count"):
        list(adapter.scan_resources(ALL, batch_size=2))
    assert len(reader.calls) == 1


@pytest.mark.parametrize("confirmation", [None, False])
def test_scan_refuses_missing_or_nonaffirmative_visibility(confirmation):
    seen = []

    def verify(generation):
        seen.append(generation)
        return confirmation

    reader = ScriptedInventorySqlReader([])
    adapter = FabricSqlInventoryQueryAdapter(
        reader=reader,
        active_generation_provider=lambda: "gen",
        sql_generation_visibility_verifier=verify if confirmation is not None else None,
    )
    with pytest.raises(InventoryQueryUnavailableError, match="visibility"):
        adapter.scan_resources(ALL)
    assert not reader.calls
    assert seen == ([] if confirmation is None else ["gen"])


def test_scan_does_not_complete_if_final_visibility_check_errors():
    checks = []

    def verify(generation):
        checks.append(generation)
        if len(checks) == 2:
            raise OSError("visibility unavailable")
        return True

    reader = SqliteInventorySqlReader({"gen": ROWS[:3]}, os_table=False)
    adapter = FabricSqlInventoryQueryAdapter(
        reader=reader,
        active_generation_provider=lambda: "gen",
        sql_generation_visibility_verifier=verify,
    )
    scan = adapter.scan_resources(ALL, batch_size=2)
    assert not next(scan).complete
    with pytest.raises(OSError, match="visibility unavailable"):
        list(scan)
    assert checks == ["gen", "gen"]


def test_scope_first_sql_binds_values_and_pins_generation(paged_reader) -> None:
    spy = SpyReader(paged_reader)
    current = ["gen-1"]
    adapter = FabricSqlInventoryQueryAdapter(
        reader=spy, active_generation_provider=lambda: current[0],
        sql_generation_visibility_verifier=lambda _generation: True,
    )
    pinned = adapter.pin_generation()
    current[0] = "gen-2"

    page = pinned.list_resources(
        SUB_A, family="os", resource_type="Microsoft.Compute/VirtualMachines", offset=3, limit=5
    )

    _count, fetch = spy.calls
    # The product generation, scope and filters are bound values, never SQL text.
    for call in spy.calls:
        for literal in ("gen-1", "sub-a"):
            assert literal not in call.sql.casefold()
        assert f"LOWER([resource_type] {COLLATION}) = ?" in call.sql
        assert call.sql.count("?") == len(call.parameters)
        assert call.parameters[:4] == ("gen-1", "sub-a", "gen-1", "sub-a")
        assert call.parameters[4:6] == ("os", "microsoft.compute/virtualmachines")
        # Scope is part of the base relations, before the family/type filters.
        assert call.sql.index("[subscription_scope_key]") < call.sql.index(
            f"[family] {COLLATION} = ?"
        )
    assert fetch.parameters[-2:] == (3, 6)
    assert f"ORDER BY [family] {COLLATION}, [resource_id] {COLLATION}" in fetch.sql
    assert "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY" in fetch.sql
    assert page.generation_id == "gen-1"
    assert page.total == len(_in(SUB_A, [r for r in ROWS if r["family"] == "os"]))
    assert all(row["subscription_id"] == "sub-a" and row["family"] == "os" for row in page.resources)
    # An unpinned adapter follows the active pointer; the pinned one cannot drift.
    assert adapter.list_resources(ALL, limit=1).generation_id == "gen-2"
    assert pinned.list_resources(ALL, limit=1).generation_id == "gen-1"


def test_exact_totals_and_nonempty_page_beyond_offset_10000(paged_reader) -> None:
    adapter = _adapter(paged_reader)
    assert len(ROWS) == 25_001
    order = expected_order(ROWS)

    first = adapter.list_resources(ALL, limit=1)
    assert first.total == 25_001 and first.has_more
    beyond = adapter.list_resources(ALL, offset=10_000, limit=500)
    assert beyond.total == 25_001
    assert_same(_ids(beyond.resources), order[10_000:10_500], "page after offset 10000")
    assert beyond.has_more

    last = adapter.list_resources(ALL, offset=25_000, limit=10)
    assert_same(_ids(last.resources), order[25_000:], "last page")
    assert len(last.resources) == 1
    assert not last.has_more
    past_end = adapter.list_resources(ALL, offset=25_001, limit=10)
    assert past_end.resources == [] and past_end.total == 25_001 and not past_end.has_more

    sub_a_order = expected_order(_in(SUB_A))
    assert adapter.list_resources(SUB_A, limit=1).total == len(sub_a_order) == 20_001
    assert_same(
        _ids(adapter.list_resources(SUB_A, offset=20_000, limit=5).resources),
        sub_a_order[20_000:], "scoped last page",
    )
    assert adapter.list_resources(SUB_B, limit=1).total == 5_000
    os_rows = [row for row in ROWS if row["family"] == "os"]
    assert adapter.list_resources(ALL, family="os", limit=1).total == len(os_rows)
    assert adapter.list_resources(ALL, family="paas", limit=1).total == len(ROWS) - len(os_rows)
    assert adapter.list_resources(
        ALL, resource_type="MICROSOFT.WEB/SITES", limit=1
    ).total == len(ROWS) - len(os_rows)


def test_count_materializes_one_row_and_page_materializes_limit_plus_one(paged_reader) -> None:
    spy = SpyReader(paged_reader)
    adapter = _adapter(spy)

    adapter.list_resources(ALL, offset=10_000, limit=500)
    assert [call.max_rows for call in spy.calls] == [1, 501]
    assert spy.returned == [1, 501]

    spy.calls.clear(), spy.returned.clear()
    adapter.get_resource(SUB_A, next(row["resource_id"] for row in ROWS if row["family"] == "os"))
    assert [call.max_rows for call in spy.calls] == [1] and spy.returned == [1]

    spy.calls.clear(), spy.returned.clear()
    adapter.list_resources(ALL, offset=25_000, limit=10_000)
    assert spy.returned == [1, 1]
    with pytest.raises(ValueError):
        adapter.list_resources(ALL, limit=10_001)
    with pytest.raises(ValueError):
        adapter.list_resources(ALL, offset=-1)


def test_order_is_deterministic_and_next_offset_is_stable(paged_reader) -> None:
    adapter = _adapter(paged_reader)
    order = expected_order(ROWS)
    walked: list[str] = []
    offset = 0
    while True:
        page = adapter.list_resources(ALL, offset=offset, limit=7_777)
        repeated = adapter.list_resources(ALL, offset=offset, limit=7_777)
        assert page.resources == repeated.resources
        walked.extend(_ids(page.resources))
        if not page.has_more:
            break
        offset += len(page.resources)
        assert offset == len(walked)
    assert_same(walked, order, "walked pages")
    assert len(set(walked)) == 25_001


def test_foreign_scope_rows_are_never_read_or_returned(paged_reader) -> None:
    spy = SpyReader(paged_reader)
    adapter = _adapter(spy)
    foreign = next(row["resource_id"] for row in ROWS if row["subscription_id"] == "sub-b" and row["family"] == "paas")

    pages = [adapter.list_resources(SUB_A, offset=offset, limit=10_000) for offset in (0, 10_000, 20_000)]
    assert {row["subscription_id"] for page in pages for row in page.resources} == {"sub-a"}
    assert sum(len(page.resources) for page in pages) == 20_001
    # Only the authorized subscription is ever a bound scope value, so SQL cannot read sub-b.
    assert all("sub-b" not in call.parameters for call in spy.calls)
    assert all(count == 1 or count <= 10_001 for count in spy.returned)

    spy.calls.clear()
    assert adapter.get_resource(SUB_A, foreign) is None
    assert adapter.get_resource(SUB_A, "/subscriptions/sub-a/missing") is None
    assert adapter.get_resource(SUB_B, foreign)["subscription_id"] == "sub-b"
    assert all(call.max_rows == 1 for call in spy.calls)
    assert [call.parameters[:4] for call in spy.calls[:2]] == [("gen-1", "sub-a") * 2] * 2
    assert "TOP (1)" in spy.calls[0].sql

    empty = Scope.from_mapping({"subscription": ["sub-a"]}).intersect(SUB_B)
    unreachable = adapter.list_resources(empty, limit=10)
    assert unreachable.total == 0 and unreachable.resources == []

    containment = adapter.list_containment(SUB_A)
    assert {row["subscription_id"] for row in containment} == {"sub-a"}
    expected_groups = {row["resource_group"].casefold() for row in _in(SUB_A)}
    assert {row["resource_group"].casefold() for row in containment if row["kind"] == "resource_group"} == expected_groups


def test_lookup_is_case_insensitive_and_absent_matches_out_of_scope(paged_reader) -> None:
    adapter = _adapter(paged_reader)
    row = next(row for row in ROWS if row["family"] == "os" and row["subscription_id"] == "sub-a")
    found = adapter.get_resource(SUB_A, row["resource_id"].upper())
    assert found["resource_id"] == row["resource_id"]
    assert found["containment"]["subscription_id"] == "/subscriptions/sub-a"
    assert adapter.get_resource(SUB_B, row["resource_id"]) is None
    assert adapter.get_resource(SUB_A, "") is None


def test_sql_adapter_never_ignores_constrained_scope_dimensions(paged_reader) -> None:
    spy = SpyReader(paged_reader)
    adapter = _adapter(spy)
    # An unattributable dimension yields no rows and issues no SQL; it is never dropped.
    unattributable = Scope.from_mapping({"subscription": ["sub-a"], "business_service": ["x"]})
    assert adapter.list_resources(unattributable).total == 0
    assert adapter.get_resource(unattributable, ROWS[0]["resource_id"]) is None
    assert adapter.list_containment(unattributable) == []
    assert spy.calls == []
    with pytest.raises(TypeError):
        adapter.list_resources({"subscription": ["sub-a"]})
    assert spy.calls == []


def test_family_availability_is_independent_of_page_and_filters(paged_reader) -> None:
    families = default_inventory_registry().families
    seen: list[tuple[Scope, str]] = []

    def availability(scope: Scope, generation: str) -> dict[str, Any]:
        seen.append((scope, generation))
        return {
            spec.family: {
                "family": spec.family, "logical_dataset": spec.logical_dataset,
                "row_count": 7, "state": "ready",
            }
            for spec in families
        }

    adapter = _adapter(paged_reader, family_availability_provider=availability)
    pages = [
        adapter.list_resources(ALL, limit=1),
        adapter.list_resources(ALL, offset=30_000, limit=1),
        adapter.list_resources(ALL, family="paas", resource_type="no/such", limit=1),
    ]
    assert pages[2].resources == [] and pages[1].resources == []
    assert pages[0].family_availability == pages[1].family_availability == pages[2].family_availability
    assert {generation for _scope, generation in seen} == {"gen-1"}


def test_generation_pinned_full_scan_has_no_duplicates_or_omissions(scan_reader) -> None:
    spy = SpyReader(scan_reader)
    current = ["gen-1"]
    verified: list[str] = []

    def visible(generation: str) -> bool:
        verified.append(generation)
        return True

    adapter = FabricSqlInventoryQueryAdapter(
        reader=spy, active_generation_provider=lambda: current[0],
        sql_generation_visibility_verifier=visible,
    )
    batches = adapter.scan_resources(ALL, batch_size=512)
    current[0] = "gen-2"  # a new generation is published while the scan is in flight

    scanned = list(batches)
    ids = [resource_id for batch in scanned for resource_id in _ids(batch.resources)]
    assert_same(ids, expected_order(ROWS), "full scan")
    assert len(set(ids)) == len(ids) == 25_001
    assert {batch.generation_id for batch in scanned} == {"gen-1"}
    assert {batch.total for batch in scanned} == {25_001}
    assert [batch.complete for batch in scanned] == [False] * (len(scanned) - 1) + [True]
    assert all(0 < len(batch.resources) <= 512 for batch in scanned)
    assert len(scanned) == 49
    assert not any(resource_id.endswith("-next") for resource_id in ids)
    # No page materializes more than batch + 1 rows and every query is generation-qualified.
    assert spy.calls[0].max_rows == 1 and {call.max_rows for call in spy.calls[1:]} == {513}
    assert all("gen-1" in call.parameters and "gen-2" not in call.parameters for call in spy.calls)
    assert verified == ["gen-1", "gen-1"]


def test_scan_is_scope_first_and_aborts_when_generation_is_not_visible(scan_reader) -> None:
    scoped = [
        row["resource_id"]
        for batch in _adapter(scan_reader).scan_resources(SUB_B, batch_size=500)
        for row in batch.resources
    ]
    assert_same(scoped, expected_order(_in(SUB_B)), "scoped scan")
    assert len(scoped) == 5_000

    spy = SpyReader(scan_reader)
    hidden = FabricSqlInventoryQueryAdapter(
        reader=spy, generation="gen-1", sql_generation_visibility_verifier=lambda _g: False
    )
    with pytest.raises(InventoryQueryUnavailableError):
        hidden.scan_resources(ALL)
    assert spy.calls == []

    answers = iter([True, False])
    flapping = FabricSqlInventoryQueryAdapter(
        reader=scan_reader, generation="gen-1",
        sql_generation_visibility_verifier=lambda _g: next(answers),
    )
    emitted: list[Any] = []
    with pytest.raises(InventoryQueryUnavailableError):
        emitted.extend(flapping.scan_resources(SUB_B, batch_size=512))
    assert emitted and not any(batch.complete for batch in emitted)


def test_scan_prefers_provider_rows_over_matching_os_rows() -> None:
    rows = ROWS[:1_000]
    reader = SqliteInventorySqlReader({"gen-1": rows})
    scanned = [
        row for batch in _adapter(reader).scan_resources(ALL, batch_size=512) for row in batch.resources
    ]
    assert_same(_ids(scanned), expected_order(rows), "deduplicated scan")
    assert all("tenant_id" in row for row in scanned)


def test_bounded_local_fallback_rejects_incomplete_coverage() -> None:
    rows = ROWS[:60]
    service = InventoryService(inventory_service_payload(rows))
    complete = BoundedLocalInventoryQueryAdapter(service=service, max_rows=len(rows))
    assert complete.list_resources(ALL, limit=100).total == len(rows)
    scanned = [r for batch in complete.scan_resources(ALL, batch_size=25) for r in batch.resources]
    assert sorted(_ids(scanned)) == sorted(_ids(rows)) and len(scanned) == len(rows)

    capped = BoundedLocalInventoryQueryAdapter(service=service, max_rows=10)
    # A configured cap is never reported as an exact total or complete scan.
    with pytest.raises(InventoryFallbackIncompleteError):
        capped.list_resources(ALL, limit=100)
    with pytest.raises(InventoryFallbackIncompleteError):
        capped.get_resource(ALL, rows[0]["resource_id"])
    with pytest.raises(InventoryFallbackIncompleteError):
        list(capped.scan_resources(ALL))
    with pytest.raises(ValueError):
        BoundedLocalInventoryQueryAdapter(service=service, max_rows=0)
