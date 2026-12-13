"""Per-generation reconciliation: success, fail-closed, single-flight, scale and parity."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from inventory_query_scenario import (
    SqliteInventorySqlReader,
    inventory_query_rows,
)
from inventory_served_parity import (
    served_generation_from,
    served_port,
    without_row_evidence,
)
from test_inventory_sql_narrative import _load_software, _payload
from test_inventory_sql_routing import (  # noqa: F401 - fixtures
    SCOPE,
    TOKEN,
    _client,
    _staged,
    product,
    readers,
)

from api.scope import Scope
from intelligence.inventory.generation_reconcile import (
    GenerationReconciler,
    InventoryReconciliationError,
    reconcile_generation,
)
from intelligence.inventory.payload_store import InventoryPayloadStore
from intelligence.inventory.product_authority import InventoryProductAuthority
from intelligence.inventory.product_reader import (
    InventorySqlReadPort,
    inventory_product_provider,
)
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
    InventorySqlReader,
)
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService
from intelligence.inventory.sql_availability import FabricSqlInventoryAvailability
from intelligence.inventory.sql_generation import FabricSqlInventoryGenerationVerifier

ALL = Scope.unrestricted()
OTHER = Scope.from_mapping({"subscription": ["sub-zzz"]})


def _checked(readers: Any) -> InventorySqlReadPort:  # noqa: F811
    """The per-request-checked reference port over the fixture's active generation."""
    served = readers.provider()
    generation = readers.product.generation
    reader = InventorySqlReader(readers.sql)
    return InventorySqlReadPort(
        adapter=FabricSqlInventoryQueryAdapter(
            reader=reader, generation=generation,
            family_availability_provider=FabricSqlInventoryAvailability(
                reader=reader, generation=generation, source=readers.legacy,
                published_software_counts=True,
                availability=served.generation.family_availability,
            ),
            sql_generation_visibility_verifier=FabricSqlInventoryGenerationVerifier(
                reader=reader, authority=InventoryProductAuthority(readers.product.root)
            ),
            resource_payload_provider=InventoryPayloadStore(readers.product.root).read,
        ),
        source=InventoryReadPort(readers.legacy),
    )


def _same(fast: Any, checked: Any, *, ignore: tuple[str, ...] = ()) -> None:
    def strip(value: Any) -> Any:
        return {k: v for k, v in value.items() if k not in ignore} if isinstance(value, dict) else value

    # Key order matters for byte-identical responses, so compare serialized forms.
    assert json.dumps(strip(fast), default=str) == json.dumps(strip(checked), default=str)


def _same_detail(fast: Any, checked: Any) -> None:
    """A group detail equals the reference's, except per-row citations, which SQL lacks."""
    _same(without_row_evidence(fast), without_row_evidence(checked), ignore=("evidence",))


# ---------------------------------------------------------------------------
# The reconciler: single flight, bounded, fail-closed, TTL-remembered failures
# ---------------------------------------------------------------------------

def _result() -> Any:
    from intelligence.inventory.generation_reconcile import GenerationReconciliation

    return GenerationReconciliation(row_count=1, subscription_count=1, seconds=0.0)


def test_reconciler_single_flights_concurrent_first_requests() -> None:
    reconciler = GenerationReconciler(wait_seconds=5.0)
    started, release = threading.Event(), threading.Event()
    runs: list[int] = []

    def slow() -> Any:
        runs.append(1)
        started.set()
        assert release.wait(5.0)
        return _result()

    outcomes: list[Any] = []

    def request() -> None:
        try:
            outcomes.append(reconciler.ensure(("gen", "hash", "etag"), slow))
        except Exception as exc:  # noqa: BLE001
            outcomes.append(exc)

    threads = [threading.Thread(target=request) for _ in range(12)]
    for thread in threads:
        thread.start()
    assert started.wait(5.0)
    release.set()
    for thread in threads:
        thread.join(5.0)
    assert len(runs) == 1 and reconciler.runs == 1
    assert len(outcomes) == 12 and all(item == _result() for item in outcomes)
    reconciler.ensure(("gen", "hash", "etag"), slow)
    assert len(runs) == 1


def test_reconciler_wait_is_bounded_and_fails_closed_while_the_run_finishes() -> None:
    reconciler = GenerationReconciler(wait_seconds=0.05)
    release = threading.Event()
    key = ("gen", "hash", "etag")
    with pytest.raises(InventoryReconciliationError, match="timed out"):
        reconciler.ensure(key, lambda: (release.wait(5.0), _result())[1])
    # The timeout is not remembered as a failure; the one run completes and then serves.
    release.set()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        try:
            reconciler.ensure(key, lambda: pytest.fail("a finished run must not repeat"))
            break
        except InventoryReconciliationError:
            time.sleep(0.01)
    else:
        pytest.fail("reconciliation never finished")
    assert reconciler.runs == 1


def test_reconciler_failure_is_remembered_until_its_ttl_and_never_serves() -> None:
    clock = SimpleNamespace(now=0.0)
    reconciler = GenerationReconciler(
        wait_seconds=5.0, failure_ttl_seconds=30.0, monotonic=lambda: clock.now
    )
    attempts: list[int] = []
    outcome = {"fail": True}

    def run() -> Any:
        attempts.append(1)
        if outcome["fail"]:
            raise InventoryQueryUnavailableError("Inventory SQL resources differ")
        return _result()

    key = ("gen", "hash", "etag")
    for _ in range(5):
        with pytest.raises(InventoryReconciliationError, match="failed reconciliation") as failure:
            reconciler.ensure(key, run)
        assert isinstance(failure.value.__cause__, InventoryQueryUnavailableError)
    assert len(attempts) == 1  # no stampede: the failure is remembered
    clock.now = 29.0
    with pytest.raises(InventoryReconciliationError):
        reconciler.ensure(key, run)
    assert len(attempts) == 1
    clock.now = 31.0
    outcome["fail"] = False
    assert reconciler.ensure(key, run) == _result()
    assert len(attempts) == 2


def test_reconciler_keys_are_bounded_to_two_and_any_key_change_reconciles_again() -> None:
    reconciler = GenerationReconciler(wait_seconds=5.0)
    runs: list[Any] = []
    for key in (("g1", "h", "e1"), ("g1", "h", "e2"), ("g2", "h", "e1")):
        reconciler.ensure(key, lambda key=key: runs.append(key) or _result())
    assert len(runs) == 3  # a new generation or a new pointer ETag reconciles
    reconciler.ensure(("g2", "h", "e1"), lambda: pytest.fail("cached"))
    reconciler.ensure(("g1", "h", "e2"), lambda: pytest.fail("cached"))
    reconciler.ensure(("g1", "h", "e1"), lambda: runs.append("again") or _result())
    assert runs[-1] == "again"  # the oldest of three was evicted (bounded size 2)


def test_reconciler_does_not_pin_estate_sized_tracebacks() -> None:
    reconciler = GenerationReconciler(wait_seconds=5.0)

    def run() -> Any:
        _rows = [object()] * 10
        raise InventoryQueryUnavailableError("Inventory SQL resources differ")

    with pytest.raises(InventoryReconciliationError):
        reconciler.ensure(("gen", "hash", "etag"), run)
    (_, cause), = reconciler._failed.values()
    assert cause.__traceback__ is None


# ---------------------------------------------------------------------------
# The provider: reconcile once, then serve without comparisons
# ---------------------------------------------------------------------------

def _provider(readers: Any, **kwargs: Any) -> Any:  # noqa: F811
    return inventory_product_provider(
        InventoryProductAuthority(readers.product.root), readers.sql,
        source_root=readers.source_root, eol_review=readers.legacy.eol_review,
        mapping_repository=readers.legacy.mapping_repository, **kwargs,
    )


@pytest.mark.parametrize("readers", ["software-mixed"], indirect=True)
def test_after_reconciliation_requests_never_rebuild_the_expected_projection(
    readers, monkeypatch  # noqa: F811
) -> None:
    provider = readers.provider
    served = provider()
    assert provider.reconciler.runs == 1

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a per-request source comparison ran")

    for name in (
        "list_resources", "list_all_resources", "get_resource", "list_containment",
        "export_rows", "narrative",
    ):
        monkeypatch.setattr(InventoryReadPort, name, forbidden)
    monkeypatch.setattr(InventoryService, "narrative_aggregates", forbidden)
    monkeypatch.setattr(FabricSqlInventoryAvailability, "__call__", forbidden)
    monkeypatch.setattr(FabricSqlInventoryAvailability, "_query_counts", forbidden)

    asset_id = served.list_resources(SCOPE, limit=1)["resources"][0]["resource_id"]
    for _ in range(2):
        provider().list_resources(SCOPE, limit=50)
        provider().list_resources(SCOPE, family="paas", limit=50)
        provider().list_all_resources(SCOPE)
        provider().export_rows(SCOPE)
        provider().resolve_asset(SCOPE, asset_id)
        provider().list_containment(SCOPE)
        provider().paas_collection(SCOPE, offset=0, limit=10)
        provider().os_collection(SCOPE, offset=0, limit=10)
        provider().narrative(SCOPE)
    assert provider.reconciler.runs == 1


def test_warm_requests_cost_the_page_queries_only(readers) -> None:  # noqa: F811
    provider = readers.provider
    provider()
    provider().list_resources(SCOPE, limit=50)  # first use of the scope: facets
    readers.sql.calls.clear()
    provider().list_resources(SCOPE, limit=50)
    assert len(readers.sql.calls) == 2  # count + page
    sql = [call[0] for call in readers.sql.calls]
    assert "COUNT" in sql[0] and "OFFSET ? ROWS" in sql[1]

    readers.sql.calls.clear()
    row = provider().list_resources(SCOPE, limit=1)["resources"][0]
    readers.sql.calls.clear()
    provider().resolve_asset(SCOPE, row["resource_id"])
    assert len(readers.sql.calls) == 2  # count + page
    readers.sql.calls.clear()
    provider().os_collection(scope := SCOPE, offset=0, limit=10)
    assert not readers.sql.calls  # the scoped group aggregate is memoized after reconciliation
    provider().os_detail("Windows|2022", scope, offset=0, limit=10)
    provider().paas_detail("microsoft.web:sites|Unknown|Unknown", scope, offset=0, limit=10)
    # Details read only their own rows: count, page and (OS) the published machine columns.
    assert len(readers.sql.calls) <= 5


@pytest.mark.parametrize("readers", [True], indirect=True)
def test_tampered_sql_fails_every_route_at_reconciliation_and_never_serves(readers) -> None:  # noqa: F811
    table = next(
        table.physical_name for table in readers.product.tables
        if table.logical_name == "inventory/os_observations"
    )
    readers.sql.connection.execute(
        f'UPDATE dbo."{table}" SET os_version = ? WHERE subscription_id = ?',
        ("Tampered", "sub-a"),
    )
    port = _staged(readers)
    calls = {
        "list_resources": lambda: port.list_resources(SCOPE, limit=10),
        "list_all_resources": lambda: port.list_all_resources(SCOPE),
        "export_rows": lambda: port.export_rows(SCOPE),
        "resolve_asset": lambda: port.resolve_asset(
            SCOPE, "/subscriptions/sub-a/providers/Microsoft.Web/sites/site"
        ),
        "list_containment": lambda: port.list_containment(SCOPE),
        "os_collection": lambda: port.os_collection(SCOPE, offset=0, limit=10),
        "paas_collection": lambda: port.paas_collection(SCOPE, offset=0, limit=10),
        "os_detail": lambda: port.os_detail("Windows|2022", SCOPE, offset=0, limit=10),
        "paas_detail": lambda: port.paas_detail("a:b|Unknown|Unknown", SCOPE, offset=0, limit=10),
        "software_detail": lambda: port.software_detail("A", "1", SCOPE),
        "os_lifecycle_group": lambda: port.os_lifecycle_group("Windows|2022", SCOPE),
        "os_lifecycle_review": lambda: port.os_lifecycle_review("Windows|2022", SCOPE),
        "narrative": lambda: port.narrative(SCOPE),
    }
    for name, call in calls.items():
        with pytest.raises(InventoryReconciliationError):
            call()
        assert name  # every route fails closed
    assert readers.provider.reconciler.runs == 1
    queries = len(readers.sql.calls)
    with pytest.raises(InventoryReconciliationError):
        calls["list_resources"]()
    assert len(readers.sql.calls) == queries  # remembered: no SQL stampede


def test_failed_generation_is_retried_only_after_the_failure_ttl(readers) -> None:  # noqa: F811
    clock = SimpleNamespace(now=0.0)
    provider = _provider(readers, monotonic=lambda: clock.now)
    table = next(
        table.physical_name for table in readers.product.tables
        if table.logical_name == "inventory/resource_observations"
    )
    readers.sql.connection.execute(f"UPDATE dbo.\"{table}\" SET resource_name = 'drifted'")
    for _ in range(3):
        with pytest.raises(InventoryReconciliationError):
            provider()
    assert provider.reconciler.runs == 1
    readers.sql.connection.execute(f"UPDATE dbo.\"{table}\" SET resource_name = resource_name")
    clock.now = 31.0
    with pytest.raises(InventoryReconciliationError):
        provider()  # still drifted: the retry fails again and is remembered anew
    assert provider.reconciler.runs == 2


def test_pointer_etag_change_reconciles_the_generation_again(readers) -> None:  # noqa: F811
    class Rotating(InventoryProductAuthority):
        etag = "etag-1"

        def read_pointer(self):
            return replace(super().read_pointer(), etag=self.etag)

        def probe_pointer_etag(self):
            return self.etag

    authority = Rotating(readers.product.root)
    provider = inventory_product_provider(
        authority, readers.sql, source_root=readers.source_root,
        eol_review=readers.legacy.eol_review, mapping_repository=readers.legacy.mapping_repository,
    )
    provider()
    provider()
    assert provider.reconciler.runs == 1
    authority.etag = "etag-2"
    provider()
    assert provider.reconciler.runs == 2
    provider()
    assert provider.reconciler.runs == 2


def test_first_use_is_single_flight_across_concurrent_requests(readers) -> None:  # noqa: F811
    provider = _provider(readers)
    original = readers.sql.query
    lock = threading.Lock()

    def slow(sql, parameters=(), *, max_rows=None):
        time.sleep(0.01)
        with lock:
            return original(sql, parameters, max_rows=max_rows)

    readers.sql.query = slow
    outcomes: list[Any] = []

    def request() -> None:
        try:
            outcomes.append(provider().list_resources(SCOPE, limit=5)["total"])
        except Exception as exc:  # noqa: BLE001
            outcomes.append(exc)

    threads = [threading.Thread(target=request) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30.0)
    assert provider.reconciler.runs == 1
    assert outcomes == [outcomes[0]] * 8 and isinstance(outcomes[0], int)


def test_reconciliation_wait_timeout_fails_closed_with_a_sanitized_503(readers) -> None:  # noqa: F811
    from intelligence.inventory.generation_reconcile import (
        GenerationReconciler as Reconciler,
    )

    provider = _provider(readers, reconciler=Reconciler(wait_seconds=0.05))
    original = readers.sql.query
    release = threading.Event()

    def blocked(sql, parameters=(), *, max_rows=None):
        release.wait(10.0)
        return original(sql, parameters, max_rows=max_rows)

    readers.sql.query = blocked
    client = _client(readers, _staged(readers, provider=provider))
    response = client.get(
        "/api/v1/inventory/paas?subscription=sub-a", headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert response.status_code == 503
    assert "reconcil" not in response.text.lower()
    release.set()
    deadline = time.monotonic() + 10.0
    while provider.reconciler.runs and time.monotonic() < deadline:
        try:
            provider()
            break
        except InventoryReconciliationError:
            time.sleep(0.02)
    assert provider.reconciler.runs == 1


@pytest.mark.parametrize("readers", [True], indirect=True)
def test_reconciliation_failure_logs_the_reconcile_route_and_class_names_only(
    readers, caplog  # noqa: F811
) -> None:
    table = next(
        table.physical_name for table in readers.product.tables
        if table.logical_name == "inventory/os_observations"
    )
    readers.sql.connection.execute(f"UPDATE dbo.\"{table}\" SET os_version = 'SECRET-VALUE'")
    client = _client(readers, _staged(readers))
    with caplog.at_level("WARNING"):
        response = client.get(
            "/api/v1/inventory/paas?subscription=sub-a",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    assert response.status_code == 503
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "route=generation_reconcile" in logged
    assert "request_route=paas_collection" in logged
    assert "SECRET-VALUE" not in logged and "SECRET-VALUE" not in response.text


@pytest.mark.parametrize("readers", [True], indirect=True)
def test_scope_never_widens_through_the_aggregate_memo(readers) -> None:  # noqa: F811
    served = readers.provider()
    warmed = served.list_resources(SCOPE, limit=5)
    assert warmed["total"] > 0
    served.os_lifecycle_group("Windows|2022", SCOPE)
    served.narrative(SCOPE)
    # Memoized aggregates of sub-a must never answer for a narrower or different scope.
    for constrained in (
        Scope.from_mapping({"subscription": ["sub-a"], "environment": ["prod"]}),
        Scope.from_mapping({"subscription": ["sub-a"], "business_service": ["x"]}),
        Scope.from_mapping({"subscription": ["sub-a"], "subscription_connection": ["demo"]}),
    ):
        page = served.list_resources(constrained, limit=5)
        assert page["resources"] == [] and page["total"] == 0
        assert page["facets"] == {"family": [], "resource_type": [], "resource_group": []}
        assert served.os_lifecycle_group("Windows|2022", constrained) is None
        assert served.narrative(constrained).aggregates["os_machine_count"] == 0
    empty = served.list_resources(OTHER, limit=5)
    assert empty["resources"] == [] and empty["total"] == 0
    assert served.resolve_asset(
        OTHER, "/subscriptions/sub-a/providers/Microsoft.Web/sites/site"
    ).resource is None


# ---------------------------------------------------------------------------
# Parity: the served port equals the per-request-checked port, byte for byte
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("readers", ["software-mixed"], indirect=True)
def test_served_responses_equal_the_checked_responses_for_every_route(readers) -> None:  # noqa: F811
    served, checked = readers.provider(), _checked(readers)
    asset_id = served.list_resources(SCOPE, limit=1)["resources"][0]["resource_id"]
    for scope in (SCOPE, ALL, OTHER, Scope.from_mapping({"subscription": ["sub-a", "sub-b"]})):
        for kwargs in (
            {}, {"limit": 1}, {"offset": 1, "limit": 1}, {"family": "paas"}, {"family": "os"},
            {"family": "software"}, {"resource_type": "MICROSOFT.WEB/SITES"},
            {"family": "paas", "resource_type": "microsoft.web/sites"}, {"query": "site"},
            {"resource_group": "rg"},
        ):
            _same(served.list_resources(scope, **kwargs), checked.list_resources(scope, **kwargs))
        _same(served.list_all_resources(scope), checked.list_all_resources(scope))
        assert served.export_rows(scope) == checked.export_rows(scope)
        assert served.list_containment(scope) == checked.list_containment(scope)
        assert served.resolve_asset(scope, asset_id) == checked.resolve_asset(scope, asset_id)
        assert served.get_resource(scope, asset_id) == checked.get_resource(scope, asset_id)
        _same(
            served.paas_collection(scope, offset=0, limit=10),
            checked.paas_collection(scope, offset=0, limit=10), ignore=("evidence",),
        )
        _same(
            served.os_collection(scope, offset=0, limit=10),
            checked.os_collection(scope, offset=0, limit=10), ignore=("evidence",),
        )
        for key in ("Windows|2022", "Missing|Missing"):
            _same_detail(
                served.os_detail(key, scope, offset=0, limit=5),
                checked.os_detail(key, scope, offset=0, limit=5),
            )
            assert served.os_lifecycle_group(key, scope) == checked.os_lifecycle_group(key, scope)
            assert served.os_lifecycle_review(key, scope) == checked.os_lifecycle_review(key, scope)
        for key in ("microsoft.web:sites|Unknown|Unknown", "a:b|Unknown|Unknown"):
            _same_detail(
                served.paas_detail(key, scope, offset=0, limit=5),
                checked.paas_detail(key, scope, offset=0, limit=5),
            )
        for name, version in (("Example App", "1.0"), ("Other App", "3.0"), ("Missing", "1.0")):
            _same_detail(
                served.software_detail(name, version, scope, offset=0, limit=5),
                checked.software_detail(name, version, scope, offset=0, limit=5),
            )
        fast, reference = served.narrative(scope), checked.narrative(scope)
        assert (fast.observed_at, fast.query_version) == (
            reference.observed_at, reference.query_version
        )
        _same(fast.aggregates, reference.aggregates, ignore=("evidence",))


# ---------------------------------------------------------------------------
# Scale: the 25,001-row corpus reconciles and serves identically within a bound
# ---------------------------------------------------------------------------

_SCALE_ROWS = [
    {**row, "environment": "prod", "os_name": "Windows Server", "os_version": "2022"}
    if row["family"] == "os"
    else {
        **row, "sku": "S1", "tier": "Standard", "runtime": "dotnet",
        "provisioning_state": "Succeeded", "os_name": "", "os_version": "",
    }
    for row in inventory_query_rows()
]


@pytest.fixture(scope="module")
def scale() -> SimpleNamespace:
    sql = SqliteInventorySqlReader({"gen-1": _SCALE_ROWS})
    _load_software(sql, "gen-1", [])
    source = InventoryService(_payload(_SCALE_ROWS, []))
    reader = InventorySqlReader(sql)

    def adapter(availability: Any) -> FabricSqlInventoryQueryAdapter:
        return FabricSqlInventoryQueryAdapter(
            reader=reader, generation="gen-1", family_availability_provider=availability,
            sql_generation_visibility_verifier=lambda _generation: True,
        )

    checked = InventorySqlReadPort(
        adapter=adapter(FabricSqlInventoryAvailability(
            reader=reader, generation="gen-1", source=source, published_software_counts=True
        )),
        source=InventoryReadPort(source),
    )
    served = served_port(
        adapter(lambda _scope, _generation: served_generation_from(
            source, "gen-1"
        ).family_availability()),
        source,
    )
    started = time.perf_counter()
    result = reconcile_generation(checked, served=served)
    return SimpleNamespace(
        checked=checked, served=served, sql=sql, reconciliation=result,
        seconds=time.perf_counter() - started,
    )


def test_reconciling_the_25001_row_corpus_is_bounded(scale) -> None:
    print(f"\nRECONCILE 25,001 rows: {scale.seconds:.2f}s, {scale.reconciliation}")
    assert scale.reconciliation.row_count == 25_001
    assert scale.reconciliation.subscription_count == 2
    assert scale.reconciliation.dimension_probe_count == 2
    assert scale.seconds < 30.0


@pytest.mark.parametrize("scope", [
    ALL, SCOPE, Scope.from_mapping({"subscription": ["sub-b"]}), OTHER,
    Scope.from_mapping({"environment": ["prod"]}),
    Scope.from_mapping({"environment": [" PROD ", "dev"], "subscription": ["sub-b"]}),
    Scope.from_mapping({"environment": ["staging"]}),
    Scope.from_mapping({"subscription": ["sub-a"], "business_service": ["payroll"]}),
    Scope.from_mapping({"environment": ["prod"], "owner": ["finance"]}),
    Scope.from_mapping({"subscription_connection": ["demo"]}),
])
def test_25001_row_responses_equal_the_checked_responses(scale, scope) -> None:
    served, checked = scale.served, scale.checked
    for kwargs in ({"limit": 500}, {"offset": 20_000, "limit": 500}, {"family": "paas", "limit": 100}):
        _same(served.list_resources(scope, **kwargs), checked.list_resources(scope, **kwargs))
    _same(served.list_all_resources(scope), checked.list_all_resources(scope))
    assert served.export_rows(scope) == checked.export_rows(scope)
    assert served.list_containment(scope) == checked.list_containment(scope)
    _same(
        served.paas_collection(scope, offset=0, limit=50),
        checked.paas_collection(scope, offset=0, limit=50), ignore=("evidence",),
    )
    got, expected = served.narrative(scope), checked.narrative(scope)
    assert (got.observed_at, got.query_version) == (expected.observed_at, expected.query_version)
    assert {k: v for k, v in got.aggregates.items() if k != "evidence"} == {
        k: v for k, v in expected.aggregates.items() if k != "evidence"
    }
    probe = "/subscriptions/sub-a/resourceGroups/rg-late/providers/microsoft.compute/virtualmachines/resource-19999"
    assert served.resolve_asset(scope, probe) == checked.resolve_asset(scope, probe)


def test_25001_row_warm_page_costs_two_queries(scale) -> None:
    scale.served.list_resources(ALL, limit=500)
    scale.sql.calls.clear()
    scale.served.list_resources(ALL, limit=500)
    assert len(scale.sql.calls) == 2


def test_tampered_rows_are_detected_by_reconciliation_at_estate_shape() -> None:
    sql = SqliteInventorySqlReader({"gen-1": _SCALE_ROWS[:2_000]})
    _load_software(sql, "gen-1", [])
    source = InventoryService(_payload(_SCALE_ROWS[:2_000], []))
    reader = InventorySqlReader(sql)
    checked = InventorySqlReadPort(
        adapter=FabricSqlInventoryQueryAdapter(
            reader=reader, generation="gen-1",
            family_availability_provider=FabricSqlInventoryAvailability(
                reader=reader, generation="gen-1", source=source,
                published_software_counts=True,
            ),
            sql_generation_visibility_verifier=lambda _generation: True,
        ),
        source=InventoryReadPort(source),
    )
    assert reconcile_generation(checked).row_count == 2_000
    sql.connection.execute(
        "DELETE FROM dbo.inventory_os_observations_product_v1 WHERE rowid = 7"
    )
    with pytest.raises(InventoryQueryUnavailableError):
        reconcile_generation(checked)
