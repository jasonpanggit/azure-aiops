from __future__ import annotations

import importlib
import importlib.util
import re
from types import SimpleNamespace

import pytest
from inventory_query_scenario import (
    DeterministicScanReader,
    ScriptedInventorySqlReader,
    inventory_query_rows,
    inventory_service_payload,
)

from api.scope import Scope
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService

RED = "WAVE0_RED: inventory query adapter not implemented"


class _ShadowReader:
    def __init__(
        self,
        rows,
        *,
        generation="generation-1",
        source_generation=None,
        availability=None,
        warnings=(),
        containment=None,
        lookup_overrides=None,
        incomplete=False,
    ):
        self.rows = rows
        self.generation = generation
        self.source = generation if source_generation is None else source_generation
        self.availability = {"os": {"state": "ready"}} if availability is None else availability
        self.warnings = warnings
        if containment is None:
            from intelligence.inventory.query_adapter import _containment_rows

            containment = _containment_rows(iter(rows))
        self.containment = containment
        self.lookup_overrides = lookup_overrides or {}
        self.incomplete = incomplete
        self.scopes = []

    def pin_generation(self):
        return self

    def source_generation(self):
        return self.source

    def list_resources(self, scope, *, family=None, resource_type=None, offset=0, limit=100):
        from intelligence.inventory.query_adapter import InventoryResourcePage

        self.scopes.append(scope.to_dict())
        return InventoryResourcePage(
            self.rows[offset : offset + limit],
            len(self.rows),
            self.generation,
            offset + limit < len(self.rows),
            self.availability,
            self.warnings,
        )

    def scan_resources(self, scope, *, batch_size=500):
        from intelligence.inventory.query_adapter import InventoryScanBatch

        self.scopes.append(scope.to_dict())
        if not self.rows:
            yield InventoryScanBatch([], self.generation, 0, not self.incomplete)
        for offset in range(0, len(self.rows), batch_size):
            batch = self.rows[offset : offset + batch_size]
            complete = offset + len(batch) == len(self.rows) and not self.incomplete
            yield InventoryScanBatch(batch, self.generation, len(self.rows), complete)

    def get_resource(self, scope, resource_id):
        self.scopes.append(scope.to_dict())
        if resource_id in self.lookup_overrides:
            return self.lookup_overrides[resource_id]
        return next((row for row in self.rows if row["resource_id"] == resource_id), None)

    def list_containment(self, scope):
        self.scopes.append(scope.to_dict())
        return self.containment


def _shadow_row(resource_id, *, subscription="sub-a", name="name"):
    return {
        "family": "paas",
        "resource_id": resource_id,
        "resource_name": name,
        "subscription_id": subscription,
        "resource_group": "rg",
    }


def test_shadow_comparison_matches_pinned_scoped_results_without_exposing_rows():
    from intelligence.inventory.query_adapter import compare_inventory_readers

    row = _shadow_row("/subscriptions/sub-a/resource")
    old, new = _ShadowReader([row]), _ShadowReader([row.copy()])
    scope = Scope.from_mapping({"subscription": ["sub-a"]})

    report = compare_inventory_readers(old, new, scope, lookup_ids=("missing",))

    assert not report.blocks_cutover
    assert report.reasons == ()
    assert all(value == scope.to_dict() for value in old.scopes + new.scopes)
    assert row["resource_id"] not in repr(report)


def test_shadow_comparison_emits_only_closed_telemetry():
    from fabric.telemetry import FabricMetrics
    from intelligence.inventory.query_adapter import compare_inventory_readers

    class Instrument:
        def __init__(self):
            self.records = []

        def add(self, value, attributes=None):
            self.records.append((value, dict(attributes or {})))

        def record(self, value, attributes=None):
            self.records.append((value, dict(attributes or {})))

    class Meter:
        def __init__(self):
            self.instruments = {}

        def create_counter(self, name, **_kwargs):
            return self.instruments.setdefault(name, Instrument())

        def create_histogram(self, name, **_kwargs):
            return self.create_counter(name)

    meter = Meter()
    metrics = FabricMetrics(meter=meter)
    row = _shadow_row("/subscriptions/sub-a/private")
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    compare_inventory_readers(_ShadowReader([row]), _ShadowReader([row]), scope, metrics=metrics)
    compare_inventory_readers(
        _ShadowReader([row]), _ShadowReader([]), scope, metrics=metrics
    )
    compare_inventory_readers(object(), _ShadowReader([]), scope, metrics=metrics)

    assert meter.instruments["fabric.inventory.shadow.comparisons"].records == [
        (1, {"outcome": "matched"}), (1, {"outcome": "blocked"}),
        (1, {"outcome": "blocked"}),
    ]
    assert meter.instruments["fabric.inventory.shadow.reasons"].records == [
        (1, {"reason": "count"}), (1, {"reason": "generation"})
    ]
    with pytest.raises(ValueError, match="metric reasons"):
        metrics.record_inventory_shadow(reasons=("/subscriptions/sub-a/private",))
    with pytest.raises(ValueError, match="metric reasons"):
        metrics.record_inventory_shadow(reasons=("count", "count"))
    metrics.record_inventory_query(
        operation="page", duration_seconds=0.25, rows_materialized=2, outcome="success"
    )
    assert meter.instruments["fabric.inventory.query.rows.materialized"].records == [
        (2, {"operation": "page", "outcome": "success"})
    ]
    for overrides in (
        {"operation": "/subscriptions/sub-a/private"},
        {"outcome": "private error"},
        {"duration_seconds": float("nan")},
        {"rows_materialized": -1},
    ):
        args = {
            "operation": "page", "duration_seconds": 0.25,
            "rows_materialized": 2, "outcome": "success",
        }
        with pytest.raises(ValueError, match="query metric"):
            metrics.record_inventory_query(**(args | overrides))
    for kind, count in (("private", 1), ("verified", -1), ("declared", True)):
        with pytest.raises(ValueError, match="table count"):
            metrics.record_inventory_product_tables(kind=kind, count=count)
    with pytest.raises(ValueError, match="product phase"), metrics.inventory_product_phase(
        "private"
    ):
        pass
    assert "private" not in repr([item.records for item in meter.instruments.values()])


def test_publication_metric_failures_do_not_mask_operation_errors(caplog):
    from fabric.telemetry import FabricMetrics

    class BrokenInstrument:
        def record(self, *_args, **_kwargs):
            raise RuntimeError("sensitive metric exporter error")

        add = record

    metrics = FabricMetrics()
    metrics.inventory_product_duration = BrokenInstrument()
    metrics.inventory_product_events = BrokenInstrument()
    with pytest.raises(ValueError, match="publication failed"), metrics.inventory_product_phase(
        "pointer"
    ):
        raise ValueError("publication failed")
    assert "Inventory product telemetry recording failed" in caplog.text
    assert "sensitive metric exporter error" not in caplog.text


@pytest.mark.parametrize("operation", ["query", "column_names"])
def test_inventory_sql_reader_reports_redacted_transport_failures(operation):
    from intelligence.inventory.query_adapter import (
        InventoryQueryUnavailableError,
        InventorySqlReader,
    )

    class BrokenReader:
        endpoint = SimpleNamespace(schema="dbo")

        def query(self, *_args, **_kwargs):
            raise OSError("private connection detail")

        def column_names(self, *_args):
            raise OSError("private connection detail")

    reader = InventorySqlReader(BrokenReader())
    with pytest.raises(InventoryQueryUnavailableError) as error:
        getattr(reader, operation)("query-or-table")
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        (_ShadowReader([], generation="first"), _ShadowReader([], generation="second"), "generation"),
        (_ShadowReader([_shadow_row("one")]), _ShadowReader([]), "count"),
        (_ShadowReader([_shadow_row("one"), _shadow_row("one")]),
         _ShadowReader([_shadow_row("one"), _shadow_row("one")]), "duplicate"),
        (_ShadowReader([_shadow_row("one")]), _ShadowReader([_shadow_row("two")]), "identity"),
        (_ShadowReader([_shadow_row("one"), _shadow_row("two")]),
         _ShadowReader([_shadow_row("two"), _shadow_row("one")]), "order"),
        (_ShadowReader([_shadow_row("one")]), _ShadowReader([_shadow_row("one", name="changed")]),
         "projection"),
        (_ShadowReader([_shadow_row("one", subscription="sub-b")]),
         _ShadowReader([_shadow_row("one", subscription="sub-b")]), "scope"),
        (_ShadowReader([], availability={"os": {"state": "ready"}}),
         _ShadowReader([], availability={"os": {"state": "degraded"}}), "availability"),
        (_ShadowReader([], warnings=("old",)), _ShadowReader([], warnings=("new",)), "warnings"),
        (_ShadowReader([], containment=[]),
         _ShadowReader([], containment=[{"id": "/subscriptions/sub-a", "subscription_id": "sub-a"}]),
         "containment"),
        (_ShadowReader([_shadow_row("one")]),
         _ShadowReader([_shadow_row("one")], lookup_overrides={"one": None}), "lookup"),
        (_ShadowReader([_shadow_row("one")], incomplete=True),
         _ShadowReader([_shadow_row("one")]), "incomplete"),
    ],
)
def test_shadow_comparison_blocks_drift(old, new, reason):
    from intelligence.inventory.query_adapter import compare_inventory_readers

    report = compare_inventory_readers(
        old, new, Scope.from_mapping({"subscription": ["sub-a"]})
    )

    assert report.blocks_cutover
    assert reason in report.reasons


def test_shadow_comparison_blocks_coverage_above_limit():
    from intelligence.inventory.query_adapter import compare_inventory_readers

    rows = [_shadow_row("one"), _shadow_row("two")]
    report = compare_inventory_readers(
        _ShadowReader(rows), _ShadowReader(rows), Scope.unrestricted(), max_rows=1
    )

    assert report.blocks_cutover
    assert report.reasons == ("limit",)


def test_shadow_compares_verified_sources_not_just_product_identifiers():
    from intelligence.inventory.query_adapter import compare_inventory_readers

    scope = Scope.unrestricted()
    old = _ShadowReader([], generation="source-1")
    same_source = _ShadowReader([], generation="product-1", source_generation="source-1")
    wrong_source = _ShadowReader([], generation="source-1", source_generation="source-2")

    assert not compare_inventory_readers(old, same_source, scope).blocks_cutover
    assert compare_inventory_readers(old, wrong_source, scope).reasons == ("generation",)


def test_shadow_refuses_unpinned_or_unidentified_readers():
    from intelligence.inventory.local_query_adapter import (
        BoundedLocalInventoryQueryAdapter,
    )
    from intelligence.inventory.query_adapter import compare_inventory_readers

    scope = Scope.unrestricted()
    identified = _ShadowReader([])
    unidentified = BoundedLocalInventoryQueryAdapter(InventoryService({}), max_rows=1)
    assert compare_inventory_readers(identified, unidentified, scope).reasons == ("unavailable",)
    forged = BoundedLocalInventoryQueryAdapter(
        InventoryService({"generation_id": "generation-1"}), max_rows=1
    )
    assert compare_inventory_readers(forged, identified, scope).reasons == ("unavailable",)
    assert compare_inventory_readers(object(), identified, scope).reasons == ("generation",)


def test_shadow_rejects_shared_lookup_and_containment_omissions():
    from intelligence.inventory.query_adapter import compare_inventory_readers

    row = _shadow_row("/subscriptions/sub-a/resource")
    old = _ShadowReader([row], containment=[], lookup_overrides={row["resource_id"]: None})
    new = _ShadowReader([row], containment=[], lookup_overrides={row["resource_id"]: None})
    report = compare_inventory_readers(
        old, new, Scope.from_mapping({"subscription": ["sub-a"]})
    )

    assert report.blocks_cutover
    assert {"lookup", "containment"} <= set(report.reasons)


def test_shadow_rejects_missing_identity_without_raising():
    from intelligence.inventory.query_adapter import compare_inventory_readers

    row = _shadow_row("one")
    row["resource_id"] = ""
    report = compare_inventory_readers(_ShadowReader([row]), _ShadowReader([row]), Scope.unrestricted())

    assert "identity" in report.reasons
    assert report.blocks_cutover


def test_sql_source_generation_comes_from_verified_manifest():
    from intelligence.inventory.query_adapter import (
        FabricSqlInventoryQueryAdapter,
        InventoryQueryUnavailableError,
    )

    active = ["product-1"]

    class Visibility:
        def __call__(self, _generation):
            return True

        def manifest_for(self, generation):
            return SimpleNamespace(
                product_generation_id=generation,
                source_generation="source-1",
            )

    reader = ScriptedInventorySqlReader([])
    adapter = FabricSqlInventoryQueryAdapter(
        reader=reader,
        active_generation_provider=lambda: active[0],
        sql_generation_visibility_verifier=Visibility(),
    ).pin_generation()
    active[0] = "product-2"
    assert adapter.source_generation() == "source-1"
    unverified = FabricSqlInventoryQueryAdapter(
        reader=reader,
        active_generation_provider=lambda: "product-1",
        sql_generation_visibility_verifier=lambda _generation: True,
    ).pin_generation()
    with pytest.raises(InventoryQueryUnavailableError, match="not independently verified"):
        unverified.source_generation()


def _sql_adapter(reader, generation_provider, *, visibility_verifier=None):
    if importlib.util.find_spec("intelligence.inventory.query_adapter") is None:
        pytest.fail(RED)
    module = importlib.import_module("intelligence.inventory.query_adapter")
    adapter_type = getattr(module, "FabricSqlInventoryQueryAdapter", None)
    if adapter_type is None:
        pytest.fail(RED)
    return adapter_type(
        reader=reader,
        active_generation_provider=generation_provider,
        sql_generation_visibility_verifier=visibility_verifier,
    )


@pytest.fixture(scope="module")
def scale_inventory():
    rows = inventory_query_rows()
    return rows, InventoryService(inventory_service_payload(rows))


def test_scale_corpus_is_reproducible_and_exercises_scope_and_order(scale_inventory):
    rows, service = scale_inventory
    assert rows == inventory_query_rows()
    assert len(rows) == len({row["resource_id"] for row in rows}) == 25_001
    assert {row["tenant_id"] for row in rows} == {"tenant-a", "tenant-b"}
    assert {row["subscription_id"] for row in rows} == {"sub-a", "sub-b"}
    assert {row["family"] for row in rows} == {"os", "paas"}
    assert {row["resource_type"] for row in rows} == {
        "microsoft.compute/virtualmachines",
        "microsoft.web/sites",
    }
    assert len({row["resource_name"] for row in rows}) < len(rows)
    assert sum(row["resource_group"] == "rg-late" for row in rows) == 1
    assert len(service.snapshot.observations) == sum(row["family"] == "os" for row in rows)
    assert len(service.snapshot.resource_observations) == sum(
        row["family"] == "paas" for row in rows
    )
    scoped = service.resources(Scope.from_mapping({"subscription": ["sub-a"]}), limit=25_001)
    expected = sorted(
        (row for row in rows if row["subscription_id"] == "sub-a"),
        key=lambda row: (row["family"], row["resource_id"]),
    )
    assert scoped["total"] == len(expected) == 20_001
    assert [row["resource_id"] for row in scoped["data"]["resources"]] == [
        row["resource_id"] for row in expected
    ]


def test_recording_reader_rejects_unexpected_or_unbounded_transport():
    reader = ScriptedInventorySqlReader([[{"resource_id": "id-1"}]])
    with pytest.raises(AssertionError, match="transport limit"):
        reader.query("SELECT resource_id", max_rows=None)
    with pytest.raises(AssertionError, match="Unexpected"):
        reader.query("SELECT resource_id", max_rows=1)


def test_scan_reader_requires_real_continuation_parameters():
    rows = [{"resource_id": f"id-{index}"} for index in range(5)]
    reader = DeterministicScanReader(
        rows, generation="generation-1", subscription="sub-a", batch_size=2
    )
    sql = "SELECT resource_id WHERE generation = ? AND subscription = ? OFFSET ? ROWS"
    assert reader.query(sql, ("generation-1", "sub-a", 0), max_rows=3) == rows[:3]
    with pytest.raises(AssertionError):
        reader.query(sql, ("generation-1", "sub-a", 3), max_rows=3)
    assert reader.query(sql, ("generation-1", "sub-a", 2), max_rows=3) == rows[2:5]
    with pytest.raises(AssertionError, match="repeated"):
        reader.query(sql, ("generation-1", "sub-a", 2), max_rows=3)

    keyset_reader = DeterministicScanReader(
        rows, generation="generation-1", subscription="sub-a", batch_size=2
    )
    keyset_sql = "SELECT resource_id WHERE generation = ? AND subscription = ? AND resource_id > ?"
    assert keyset_reader.query(keyset_sql, ("generation-1", "sub-a", ""), max_rows=3) == rows[:3]
    with pytest.raises(AssertionError):
        keyset_reader.query(keyset_sql, ("generation-1", "sub-a", "id-0"), max_rows=3)
    assert keyset_reader.query(
        keyset_sql, ("generation-1", "sub-a", "id-1"), max_rows=3
    ) == rows[2:5]


def test_scope_first_sql_binds_values_and_pins_generation():
    subscription = "sub-a'; select 1 --"
    generation = "generation-1'; SELECT 2 --"
    resource_type = "microsoft.web/sites'; select 3 --"
    reader = ScriptedInventorySqlReader([[{"total_count": 0}], []])
    generations = []

    def active_generation():
        generations.append(generation)
        return generation

    adapter = _sql_adapter(reader, active_generation)
    adapter.list_resources(
        Scope.from_mapping({"subscription": [subscription]}),
        family="paas",
        resource_type=resource_type,
        offset=0,
        limit=10,
    )

    assert generations == [generation]
    assert len(reader.calls) == 2
    for call in reader.calls:
        sql = call.sql.casefold()
        assert re.search(r"\bwhere\b", sql)
        assert "subscription_id" in sql and "product_generation_id" in sql
        assert "family" in sql and "resource_type" in sql
        predicates = sql[sql.index("where") :]
        assert all(
            name in predicates
            for name in ("subscription_id", "product_generation_id", "family", "resource_type")
        )
        assert "?" in sql
        assert subscription not in call.sql
        assert generation not in call.sql
        assert resource_type not in call.sql
        assert subscription in call.parameters
        assert generation in call.parameters
        assert resource_type in call.parameters
    assert not reader.results


def test_count_materializes_one_row_and_page_materializes_limit_plus_one(scale_inventory):
    rows, _service = scale_inventory
    expected = sorted(
        (row for row in rows if row["subscription_id"] == "sub-a"),
        key=lambda row: (row["family"], row["resource_id"]),
    )
    reader = ScriptedInventorySqlReader(
        [[{"total_count": len(expected)}], expected[:6]]
    )
    adapter = _sql_adapter(reader, lambda: "product-generation-1")

    page = adapter.list_resources(
        Scope.from_mapping({"subscription": ["sub-a"]}), offset=0, limit=5
    )
    count_calls = [call for call in reader.calls if "count" in call.sql.casefold()]
    page_calls = [call for call in reader.calls if "count" not in call.sql.casefold()]
    assert len(count_calls) == len(page_calls) == 1
    assert count_calls[0].max_rows == 1
    assert page_calls[0].max_rows == 6
    assert page.total == len(expected)
    assert [row["resource_id"] for row in page.resources] == [
        row["resource_id"] for row in expected[:5]
    ]

    lookup_reader = ScriptedInventorySqlReader([[expected[-1]]])
    lookup_adapter = _sql_adapter(lookup_reader, lambda: "product-generation-1")
    found = lookup_adapter.get_resource(
        Scope.from_mapping({"subscription": ["sub-a"]}),
        expected[-1]["resource_id"],
    )
    assert found["resource_id"] == expected[-1]["resource_id"]
    assert len(lookup_reader.calls) == 1
    lookup_call = lookup_reader.calls[0]
    assert lookup_call.max_rows == 1
    assert "sub-a" in lookup_call.parameters
    assert "product-generation-1" in lookup_call.parameters
    assert expected[-1]["resource_id"] in lookup_call.parameters


@pytest.mark.parametrize(
    ("total", "offset", "rows"),
    [(2, 0, []), (0, 0, [{}]), (1, 2, [{}])],
)
def test_sql_page_rejects_rows_inconsistent_with_count(total, offset, rows):
    from intelligence.inventory.query_adapter import InventoryQueryUnavailableError

    reader = ScriptedInventorySqlReader([[{"total_count": total}], rows])
    adapter = _sql_adapter(reader, lambda: "product-generation-1")

    with pytest.raises(InventoryQueryUnavailableError, match="page does not match"):
        adapter.list_resources(Scope.unrestricted(), offset=offset, limit=1)


def test_sql_page_after_end_is_empty():
    reader = ScriptedInventorySqlReader([[{"total_count": 1}], []])
    adapter = _sql_adapter(reader, lambda: "product-generation-1")

    page = adapter.list_resources(Scope.unrestricted(), offset=2, limit=1)

    assert page.total == 1
    assert page.resources == []
    assert page.has_more is False


def test_service_exposes_truncation_to_bounded_local_fallback(scale_inventory):
    rows, service = scale_inventory
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    capped = service.resources(scope, limit=10_000)
    assert capped["total"] == 20_001
    assert len(capped["data"]["resources"]) == 10_000

    small_rows = [row for row in rows if row["subscription_id"] == "sub-a"][:3]
    complete = InventoryService(inventory_service_payload(small_rows)).resources(
        scope, limit=10_000
    )
    assert complete["total"] == len(complete["data"]["resources"]) == 3


def test_unrepresented_scope_dimension_does_not_broaden_local_results(scale_inventory):
    _rows, service = scale_inventory
    scope = Scope.from_mapping(
        {"subscription": ["sub-a"], "support_team": ["unrepresented-team"]}
    )
    result = service.resources(scope, limit=10)
    assert result["total"] == 0
    assert result["data"]["resources"] == []


def test_sql_adapter_does_not_ignore_constrained_scope_dimensions():
    if importlib.util.find_spec("intelligence.inventory.query_adapter") is None:
        pytest.fail(RED)
    module = importlib.import_module("intelligence.inventory.query_adapter")
    if not all(
        hasattr(module, name)
        for name in ("FabricSqlInventoryQueryAdapter", "InventoryQueryUnavailableError")
    ):
        pytest.fail(RED)
    reader = ScriptedInventorySqlReader([[{"total_count": 0}], []])
    adapter = _sql_adapter(reader, lambda: "product-generation-1")
    scope = Scope.from_mapping(
        {"subscription": ["sub-a"], "support_team": ["unrepresented-team"]}
    )
    try:
        page = adapter.list_resources(scope, offset=0, limit=10)
    except (ValueError, module.InventoryQueryUnavailableError):
        assert not reader.calls
    else:
        assert page.total == 0 and not page.resources
        for call in reader.calls:
            sql = call.sql.casefold()
            false_predicate = re.search(r"\b(?:1\s*=\s*0|0\s*=\s*1)\b", sql)
            assert false_predicate or (
                "support_team" in sql and "unrepresented-team" in call.parameters
            )


def test_bounded_local_fallback_rejects_incomplete_coverage(scale_inventory):
    if importlib.util.find_spec("intelligence.inventory.query_adapter") is None:
        pytest.fail(RED)
    module = importlib.import_module("intelligence.inventory.query_adapter")
    if not all(
        hasattr(module, name)
        for name in ("BoundedLocalInventoryQueryAdapter", "InventoryFallbackIncompleteError")
    ):
        pytest.fail(RED)

    rows, _service = scale_inventory
    scoped_rows = [row for row in rows if row["subscription_id"] == "sub-a"][:4]
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    complete_service = InventoryService(inventory_service_payload(scoped_rows[:3]))
    incomplete_service = InventoryService(inventory_service_payload(scoped_rows))
    complete = module.BoundedLocalInventoryQueryAdapter(
        service=complete_service, max_rows=3
    )
    incomplete = module.BoundedLocalInventoryQueryAdapter(
        service=incomplete_service, max_rows=3
    )

    page = complete.list_resources(scope, offset=0, limit=3)
    assert page.total == len(page.resources) == 3
    with pytest.raises(module.InventoryFallbackIncompleteError):
        incomplete.list_resources(scope, offset=0, limit=3)


def test_generation_pinned_full_scan_has_no_duplicates_or_omissions(scale_inventory):
    rows, _service = scale_inventory
    expected = sorted(
        (row for row in rows if row["subscription_id"] == "sub-a"),
        key=lambda row: (row["family"], row["resource_id"]),
    )
    generation = "product-generation-1"
    batch_size = 512
    generation_captures = []

    def active_generation():
        generation_captures.append(generation)
        return generation

    reader = DeterministicScanReader(
        expected, generation=generation, subscription="sub-a", batch_size=batch_size
    )
    adapter = _sql_adapter(
        reader, active_generation, visibility_verifier=lambda value: value == generation
    )
    batches = list(
        adapter.scan_resources(
            Scope.from_mapping({"subscription": ["sub-a"]}),
            batch_size=batch_size,
        )
    )
    actual = [row["resource_id"] for batch in batches for row in batch.resources]
    assert generation_captures == [generation]
    assert all(batch.generation_id == generation for batch in batches)
    assert actual == [row["resource_id"] for row in expected]
    assert len(actual) == len(set(actual)) == len(expected)
    assert reader.calls

    active = [generation]
    changing_reader = DeterministicScanReader(
        expected, generation=generation, subscription="sub-a", batch_size=batch_size
    )
    changing_adapter = _sql_adapter(
        changing_reader, lambda: active[0], visibility_verifier=lambda value: value == generation
    )
    changing_scan = iter(
        changing_adapter.scan_resources(
            Scope.from_mapping({"subscription": ["sub-a"]}),
            batch_size=batch_size,
        )
    )
    first = next(changing_scan)
    active[0] = "product-generation-2"
    module = importlib.import_module("intelligence.inventory.query_adapter")
    try:
        rest = list(changing_scan)
    except module.InventoryQueryUnavailableError:
        pass
    else:
        retained = [first, *rest]
        assert all(batch.generation_id == generation for batch in retained)
        assert [row["resource_id"] for batch in retained for row in batch.resources] == [
            row["resource_id"] for row in expected
        ]


def test_exact_totals_and_nonempty_page_beyond_offset_10000(scale_inventory):
    rows, service = scale_inventory
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    expected = sorted(
        (row for row in rows if row["subscription_id"] == "sub-a"),
        key=lambda row: (row["family"], row["resource_id"]),
    )
    assert len(expected) == 20_001

    port = InventoryReadPort(service)
    actual = port.list_resources(scope, offset=10_000, limit=25)
    paas = port.list_resources(scope, family="paas", resource_type="Microsoft.Web/Sites")
    empty_page = port.list_resources(scope, offset=50_000, limit=25)
    expected_paas = [row for row in expected if row["family"] == "paas"]
    lookup = port.get_resource(scope, expected[-1]["resource_id"])
    containment = {row["id"] for row in port.list_containment(scope)}
    out_of_scope = next(row for row in rows if row["subscription_id"] == "sub-b")
    if (
        actual["total"] != len(expected)
        or [row["resource_id"] for row in actual["resources"]]
        != [row["resource_id"] for row in expected[10_000:10_025]]
        or paas["total"] != len(expected_paas)
        or [row["resource_id"] for row in paas["resources"]]
        != [row["resource_id"] for row in expected_paas[:100]]
        or lookup is None
        or lookup["resource_id"] != expected[-1]["resource_id"]
        or port.get_resource(scope, out_of_scope["resource_id"]) is not None
        or port.get_resource(scope, "missing-resource") is not None
        or empty_page["resources"]
        or empty_page["family_availability"] != actual["family_availability"]
        or "/subscriptions/sub-a/resourcegroups/rg-late" not in containment
    ):
        pytest.fail(RED)
