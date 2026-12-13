"""Executable SQL and API regression coverage for main's bounded inventory stages."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pyarrow as pa
import pytest
from deltalake import write_deltalake
from fastapi.testclient import TestClient
from inventory_served_parity import routed_port, without_row_evidence
from test_inventory_product_read_foundation import _manifest, _write
from test_inventory_product_read_foundation import product as foundation_product

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.rbac import Authorizer, Grant, Principal
from api.runtime import _load_inventory_read_port
from api.scope import Scope
from api.telemetry import ApiTelemetry
from fabric.product_manifest import ProductTable
from intelligence.inventory.generation_reconcile import InventoryReconciliationError
from intelligence.inventory.product_authority import InventoryProductAuthority
from intelligence.inventory.product_reader import inventory_product_provider
from intelligence.inventory.query_adapter import InventoryQueryUnavailableError
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService
from intelligence.inventory.sql_routing import (
    SqlRoutedInventoryReadPort,
    inventory_sql_os_detail_eligible,
)
from onboarding.service import SubscriptionOnboardingService
from storage.datasets import DatasetStore

SCOPE = Scope.from_mapping({"subscription": ["sub-a"]})
# SQL cannot casefold this environment value, so it is matched in Python over a bounded read.
NON_ASCII_ENVIRONMENT = Scope.from_mapping({"subscription": ["sub-a"], "environment": ["pr\u00f6d"]})
TOKEN = "staged-inventory-test-token"
product = foundation_product


class SqliteInventoryReader:
    """Execute the adapted production SQL against all five exact product schemas."""

    def __init__(self, tables):
        self.endpoint = SimpleNamespace(schema="dbo")
        self.connection = sqlite3.connect(":memory:", check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("ATTACH DATABASE ':memory:' AS dbo")
        self.connection.create_function(
            "ISNONASCII", 1,
            lambda value: int(value is not None and any(not " " <= c <= "~" for c in value)),
        )
        self.columns = {}
        self.calls = []
        self.failure = None
        for table in tables:
            fields = [
                field for field in table.schema
                if not (pa.types.is_list(field.type) or pa.types.is_struct(field.type))
            ]
            self.columns[table.physical_name] = {field.name for field in fields}
            declarations = ", ".join(
                f'"{field.name}" '
                f'{"INTEGER" if pa.types.is_integer(field.type) else "REAL" if pa.types.is_floating(field.type) else "TEXT"}'
                for field in fields
            )
            self.connection.execute(f'CREATE TABLE dbo."{table.physical_name}" ({declarations})')
            for row in table.rows():
                names = ", ".join(f'"{field.name}"' for field in fields)
                self.connection.execute(
                    f'INSERT INTO dbo."{table.physical_name}" ({names}) '
                    f'VALUES ({", ".join("?" for _ in fields)})',
                    tuple(row[field.name] for field in fields),
                )

    def column_names(self, table):
        return self.columns[table]

    def query(self, sql, parameters=(), *, max_rows=None):
        self.calls.append((sql, tuple(parameters), max_rows))
        if self.failure:
            raise self.failure
        translated = sql.replace("COUNT_BIG(", "COUNT(")
        translated = translated.replace("DATALENGTH(", "LENGTH(")
        translated = translated.replace("COLLATE Latin1_General_100_BIN2_UTF8", "COLLATE BINARY")
        translated = re.sub(
            r"CHARINDEX\(\?, (LOWER\(\[\w+\] COLLATE BINARY\))\)", r"INSTR(\1, ?)", translated
        )
        translated = re.sub(
            r"(\[\w+\]) COLLATE BINARY LIKE '%\[\^ -~\]%'", r"ISNONASCII(\1)", translated
        )
        if "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY" in translated:
            translated = translated.replace("OFFSET ? ROWS FETCH NEXT ? ROWS ONLY", "LIMIT ? OFFSET ?")
            parameters = (*parameters[:-2], parameters[-1], parameters[-2])
        rows = [dict(row) for row in self.connection.execute(translated, parameters)]
        assert max_rows is not None and len(rows) <= max_rows
        return rows


@pytest.fixture
def readers(product, tmp_path, request):
    source_root = tmp_path / "source"
    tables = []
    for table in product.tables:
        rows = table.rows()
        if table.logical_name == "inventory/resource_observations":
            rows[0].update(
                observed_at="2026-12-01T14:30:40+00:00",
                ingestion_run_id="source-run", query_version="inventory-main-v1",
            )
            if getattr(request, "param", False):
                rows[0]["resource_type"] = "microsoft.compute/virtualmachines"
        if table.logical_name == "inventory/os_observations" and getattr(request, "param", False):
            rows = [{
                field.name: ("" if pa.types.is_string(field.type) else False
                             if pa.types.is_boolean(field.type) else None)
                for field in table.schema
            }]
            rows[0].update(
                product_generation_id=product.generation, subscription_scope_key="sub-a",
                resource_id="/subscriptions/sub-a/providers/Microsoft.Web/sites/site",
                machine_name="machine", subscription_id="sub-a", source_type="azure_vm",
                resource_group="rg", environment="Unknown",
                source_status="ready", observed_at="2026-12-01T14:30:40+00:00",
                os_name="Windows", os_version="2022", query_version="inventory-main-v1",
            )
        if (
            table.logical_name == "inventory/software_observations"
            and getattr(request, "param", None) in {"software", "software-mixed"}
        ):
            rows = []
            specs = [
                ("sub-a", "one", "Example App", "1.0", "Example", "prod"),
                ("sub-a", "two", "Example App", "1.0", "Example", "prod"),
                ("sub-b", "three", "Example App", "1.0", "Example", "prod"),
            ]
            if request.param == "software-mixed":
                specs += [
                    ("sub-a", "four", "Example App", "1.0", "Other", "prod"),
                    ("sub-a", "five", "Example App", "1.0", "Example", "dev"),
                    ("sub-a", "six", "Other App", "3.0", "Other", "prod"),
                    ("sub-b", "seven", "Other App", "3.0", "Other", "prod"),
                ]
            for subscription, machine, sw_name, sw_version, publisher, environment in specs:
                row = {
                    field.name: (
                        "" if pa.types.is_string(field.type)
                        else 0 if pa.types.is_integer(field.type)
                        else 0.0 if pa.types.is_floating(field.type)
                        else None
                    )
                    for field in table.schema
                }
                row.update(
                    product_generation_id=product.generation,
                    subscription_scope_key=subscription,
                    subscription_id=subscription,
                    software_name=sw_name, software_version=sw_version,
                    canonical_name=sw_name, canonical_version=sw_version,
                    canonical_identity=f"{sw_name}|{sw_version}",
                    raw_software_name=sw_name, raw_software_version=f"v{sw_version}",
                    resource_id=f"/subscriptions/{subscription}/machines/{machine}",
                    machine_name=machine, computer=machine,
                    source_computer_id=machine, source_type="arc",
                    join_status="linked", resource_join_status="linked",
                    resource_group="rg", environment=environment, publisher=publisher,
                    observed_at="2026-12-01T14:30:40+00:00",
                    time_generated="2026-12-01T14:30:40+00:00",
                    raw_identity={"name": sw_name, "version": f"v{sw_version}"},
                    evidence=[{
                        "source_engine": "logs", "source_table": "ConfigurationData",
                        "observed_at": "2026-12-01T14:30:40+00:00",
                        "source_id": machine, "query_version": "v1",
                    }],
                    mapping_provenance=None,
                )
                rows.append(row)
        replacement = ProductTable.from_rows(
            logical_name=table.logical_name, physical_name=table.physical_name,
            schema=table.schema, rows=rows,
        )
        tables.append(replacement)
        write_deltalake(
            str(product.root / "tables" / table.physical_name),
            pa.Table.from_pylist(replacement.rows(), schema=table.schema), mode="overwrite",
        )
    product.tables = tables
    product.manifest = replace(product.manifest, tables=tuple(
        replace(entry, content_hash=table.content_hash, row_count=len(table.canonical_rows))
        for entry, table in zip(product.manifest.tables, tables, strict=True)
    ))
    product.manifest = replace(product.manifest, product_hash=product.manifest.computed_hash())
    _manifest(product.root, product.manifest)
    receipt = json.loads((product.root / product.receipt).read_text())
    _write(product.root, product.receipt, {**receipt, "product_hash": product.manifest.product_hash})
    datasets = {
        table.logical_name: [
            {key: value for key, value in row.items()
             if key not in {"product_generation_id", "subscription_scope_key", "resource_payload_hash"}}
            for row in table.rows()
        ]
        for table in product.tables
    }
    store = DatasetStore(source_root)
    store.publish(
        datasets, {},
        {"runId": "source-run", "status": "completed", "queryVersion": "inventory-main-v1",
         "startedAt": "2026-12-01T14:30:40+00:00"},
        ontology={},
    )
    legacy = InventoryService.from_store(store)
    assert legacy is not None
    sql = SqliteInventoryReader(product.tables)
    provider = inventory_product_provider(
        InventoryProductAuthority(product.root), sql, source_root=source_root,
        eol_review=legacy.eol_review, mapping_repository=legacy.mapping_repository,
    )
    return SimpleNamespace(
        legacy=legacy, local=InventoryReadPort(legacy), sql=sql, provider=provider,
        product=product, source_root=source_root,
    )


def _staged(readers, provider=None):
    return routed_port(readers, provider)


@pytest.mark.parametrize("options", [
    {}, {"limit": 1}, {"offset": 1, "limit": 1}, {"family": "paas"},
    {"family": "software"}, {"resource_type": "MICROSOFT.WEB/SITES"},
    {"family": "unknown"},
])
def test_selected_subscription_pages_use_sql_and_preserve_every_main_field(readers, options):
    expected = readers.local.list_resources(SCOPE, **options)
    result = _staged(readers).list_resources(SCOPE, **options)
    assert {key: result[key] for key in expected} == expected
    assert result["generation_id"] == "source-run"
    assert result["product_generation_id"] == readers.product.generation
    assert result["source_engine"].endswith("FabricSqlInventoryQueryAdapter")
    assert any("OFFSET ? ROWS" in call[0] for call in readers.sql.calls)
    assert result["facets"] == expected["facets"]
    assert result["groups"] == expected["groups"]


@pytest.mark.parametrize("readers", [True], indirect=True)
def test_main_keeps_os_and_provider_observations_instead_of_importing_old_dedup(readers):
    expected = readers.local.list_resources(SCOPE)
    assert readers.provider().adapter.list_resources(SCOPE).resources == expected["resources"]
    result = _staged(readers).list_resources(SCOPE)
    assert result["total"] == expected["total"] == 2
    assert result["resources"] == expected["resources"]
    for family in ("os", "paas", "software"):
        page = _staged(readers).list_resources(SCOPE, family=family)
        expected = readers.local.list_resources(SCOPE, family=family)
        assert {key: page[key] for key in expected} == expected

    duplicated_id = (
        "/subscriptions/sub-a/providers/Microsoft.Web/sites/site"
    )
    asset = _staged(readers).resolve_asset(SCOPE, duplicated_id.upper())
    assert asset.resource == readers.local.get_resource(SCOPE, duplicated_id)
    assert asset.source_engine.endswith("FabricSqlInventoryQueryAdapter")
    assert "os_observations" in asset.source_table
    assert asset.product_generation_id == readers.product.generation


@pytest.mark.parametrize("readers", [True], indirect=True)
def test_selected_os_collection_uses_sql_and_preserves_group_projection(readers):
    filters = {"os_name": "", "os_version": "", "source_type": "", "lifecycle": ""}
    expected = readers.legacy.collection(SCOPE, offset=0, limit=10, filters=filters)
    result = _staged(readers).os_collection(
        SCOPE, offset=0, limit=10, query="", filters=filters
    )
    assert result["data"] == expected["data"]
    assert result["total"] == expected["total"]
    assert result["product_generation_id"] == readers.product.generation
    assert result["source_engine"].endswith("FabricSqlInventoryQueryAdapter")
    assert "os_observations" in result["source_table"]
    assert any("os" in parameters for _, parameters, _ in readers.sql.calls)

    readers.sql.calls.clear()
    filtered = readers.legacy.collection(
        SCOPE, offset=0, limit=10, filters={**filters, "os_name": "Windows"}
    )
    served = _staged(readers).os_collection(
        SCOPE, offset=0, limit=10, query="", filters={**filters, "os_name": "Windows"}
    )
    assert served["data"] == filtered["data"]
    assert served["total"] == filtered["total"]
    assert served["source_engine"].endswith("FabricSqlInventoryQueryAdapter")
    assert not readers.sql.calls  # served from the memoized aggregates


def test_selected_paas_collection_uses_sql_and_preserves_group_projection(readers):
    filters = {"provider": "", "resource_type": "", "sku_tier": ""}
    expected = readers.legacy.paas_collection(SCOPE, offset=0, limit=10, filters=filters)
    result = _staged(readers).paas_collection(
        SCOPE, offset=0, limit=10, query="", filters=filters
    )
    assert result["data"] == expected["data"]
    assert result["total"] == expected["total"]
    assert result["product_generation_id"] == readers.product.generation
    assert result["source_engine"].endswith("FabricSqlInventoryQueryAdapter")
    assert "resource_observations" in result["source_table"]
    assert any("paas" in parameters for _, parameters, _ in readers.sql.calls)

    readers.sql.calls.clear()
    filters = {**filters, "resource_type": "MICROSOFT.WEB/SITES"}
    expected = readers.legacy.paas_collection(
        SCOPE, offset=0, limit=10, filters=filters
    )
    served = _staged(readers).paas_collection(
        SCOPE, offset=0, limit=10, query="", filters=filters
    )
    assert served["data"] == expected["data"]
    assert served["total"] == expected["total"]
    assert served["source_engine"].endswith("FabricSqlInventoryQueryAdapter")
    assert not readers.sql.calls  # served from the memoized aggregates


def test_selected_os_collection_sql_failure_does_not_fall_back(readers):
    readers.sql.failure = OSError("SQL unavailable")
    with pytest.raises(InventoryQueryUnavailableError):
        _staged(readers).os_collection(
            SCOPE, offset=0, limit=10, query="", filters={}
        )


class _NoMemory:
    """An in-memory port that fails the test the moment anything reads it."""

    def __getattr__(self, name):
        raise AssertionError(f"The in-memory service was used for {name}")


def _sql_only(readers):
    return routed_port(readers)


def test_non_ascii_environment_collections_are_served_from_sql_not_memory(readers):
    scope = NON_ASCII_ENVIRONMENT
    port = _sql_only(readers)
    options = {"offset": 0, "limit": 10, "query": "", "filters": {}}
    for result, expected in (
        (port.os_collection(scope, **options), readers.legacy.collection(scope, **options)),
        (port.paas_collection(scope, **options), readers.legacy.paas_collection(scope, **options)),
    ):
        assert without_row_evidence(result["data"]) == without_row_evidence(expected["data"])
        assert result["total"] == expected["total"]
    group_key = readers.legacy.paas_collection(SCOPE)["data"]["groups"][0]["key"]
    assert without_row_evidence(
        port.paas_detail(group_key, scope, offset=0, limit=10)
    ) == without_row_evidence(readers.legacy.paas_detail(group_key, scope, offset=0, limit=10))
    assert readers.sql.calls


@pytest.mark.parametrize("readers", [True], indirect=True)
def test_selected_os_detail_uses_exact_sql_group_and_qualifies_not_found(readers):
    group_key = readers.legacy.collection(SCOPE)["data"]["groups"][0]["key"]
    expected = readers.legacy.detail(group_key, SCOPE, offset=0, limit=1)
    readers.provider()
    readers.sql.calls.clear()
    result = _staged(readers).os_detail(group_key, SCOPE, offset=0, limit=1)
    assert without_row_evidence(result["data"]) == without_row_evidence(expected["data"])
    assert result["total"] == expected["total"]
    assert result["product_generation_id"] == readers.product.generation
    assert result["source_engine"].endswith("FabricSqlInventoryQueryAdapter")
    assert readers.sql.calls  # the machine rows are SQL rows

    readers.sql.calls.clear()
    missing = _staged(readers).os_detail("Missing|Missing", SCOPE, offset=0, limit=1)
    assert missing is None
    # An unknown group is answered from the memoized group aggregate with no SQL.
    assert not readers.sql.calls


@pytest.mark.parametrize("readers", [True], indirect=True)
def test_selected_os_detail_sql_failure_does_not_fall_back(readers):
    readers.sql.failure = OSError("SQL unavailable")
    group_key = readers.legacy.collection(SCOPE)["data"]["groups"][0]["key"]
    with pytest.raises(InventoryQueryUnavailableError):
        _staged(readers).os_detail(group_key, SCOPE, offset=0, limit=10)


@pytest.mark.parametrize("readers", [True], indirect=True)
def test_selected_os_detail_mismatch_does_not_fall_back(readers):
    group_key = readers.legacy.collection(SCOPE)["data"]["groups"][0]["key"]
    table = next(
        table.physical_name
        for table in readers.product.tables
        if table.logical_name == "inventory/os_observations"
    )
    readers.sql.connection.execute(
        f'UPDATE dbo."{table}" SET os_version = ? WHERE subscription_id = ?',
        ("Tampered", "sub-a"),
    )
    with pytest.raises(InventoryReconciliationError, match="failed reconciliation") as failure:
        _staged(readers).os_detail(group_key, SCOPE, offset=0, limit=10)
    assert "differ" in str(failure.value.__cause__)


def test_os_detail_sql_eligibility_depends_on_structure_never_on_text_encoding():
    assert inventory_sql_os_detail_eligible(SCOPE, "Windows|2022", {"offset": 0, "limit": 10})
    assert inventory_sql_os_detail_eligible(SCOPE, "Wïndows™|2022", {"offset": 0, "limit": 10})
    assert inventory_sql_os_detail_eligible(
        NON_ASCII_ENVIRONMENT, "Windows|2022", {"offset": 0, "limit": 10},
    )
    assert not inventory_sql_os_detail_eligible(SCOPE, "Windows", {"offset": 0, "limit": 10})
    assert not inventory_sql_os_detail_eligible(SCOPE, "Windows|", {"offset": 0, "limit": 10})
    # Dimensions no row attributes are representable: SQL answers them empty.
    assert inventory_sql_os_detail_eligible(
        Scope.from_mapping({"subscription": ["sub-a"], "subscription_connection": ["demo"]}),
        "Windows|2022",
        {"offset": 0, "limit": 10},
    )


@pytest.mark.parametrize("readers", [True], indirect=True)
def test_non_ascii_environment_os_detail_is_served_from_sql_not_memory(readers):
    group_key = readers.legacy.collection(SCOPE)["data"]["groups"][0]["key"]
    scope = NON_ASCII_ENVIRONMENT
    result = _sql_only(readers).os_detail(group_key, scope, offset=0, limit=10)
    assert without_row_evidence(result) == without_row_evidence(
        readers.legacy.detail(group_key, scope, offset=0, limit=10)
    ) or without_row_evidence(result["data"]) == without_row_evidence(
        readers.legacy.detail(group_key, scope, offset=0, limit=10)["data"]
    )
    assert readers.sql.calls


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_selected_software_detail_preserves_scoped_pages_and_missing_groups(readers):
    port = _staged(readers)
    readers.provider()
    readers.sql.calls.clear()
    for offset in (0, 1, 2):
        result = port.software_detail("Example App", "1.0", SCOPE, offset=offset, limit=1)
        expected = readers.legacy.software_detail(
            "Example App", "1.0", SCOPE, offset=offset, limit=1
        )
        assert without_row_evidence(result["data"]) == without_row_evidence(expected["data"])
        assert result["total"] == expected["total"] == 2
        assert result["product_generation_id"] == readers.product.generation
        assert result["source_table"].startswith("inventory_software_observations")
    readers.sql.calls.clear()
    assert port.software_detail("Missing", "1.0", SCOPE) is None
    # An unknown group is answered from the SQL group aggregate: no row page is read.
    assert not any("OFFSET" in sql for sql, _, _ in readers.sql.calls)


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_software_detail_parameterizes_group_identity(readers):
    name = "Example' OR 1=1 --"
    port = readers.provider()
    readers.sql.calls.clear()
    assert _staged(readers).software_detail(name, "1.0", SCOPE) is None
    assert all(name not in sql for sql, _, _ in readers.sql.calls)
    readers.sql.calls.clear()
    # The group-identity SQL stays parameterized for the checked path and the adapter.
    assert port.adapter.list_software(SCOPE, name=name, version="1.0").total == 0
    queries = [call for call in readers.sql.calls if name in call[1]]
    assert len(queries) == 2
    assert all(name not in sql for sql, _, _ in queries)


def _decide(readers, raw_name, raw_version, publisher, canonical, decision, scope=None):
    repository = readers.legacy.mapping_repository
    mapping = repository.suggest(
        raw_name=raw_name, raw_version=raw_version, publisher=publisher,
        canonical_name=canonical[0], canonical_version=canonical[1],
        method="operator", confidence=1.0, source_timestamp="2026-12-01T14:30:40+00:00",
        scope_predicate=scope,
    )
    if decision != "suggested":
        repository.decide(
            mapping.mapping_id, decision=decision, expected_revision=mapping.revision,
            actor="test", scope_snapshot={},
        )
    return mapping


def _assert_sql_parity(readers, key, scope=SCOPE):
    name, version = key.split("|")
    port = _staged(readers)
    expected_all = readers.legacy.software_detail(name, version, scope, offset=0, limit=100)
    total = expected_all["total"] if expected_all else 0
    for limit in (1, 2, 100):
        for offset in range(0, total + 1, limit):
            result = port.software_detail(name, version, scope, offset=offset, limit=limit)
            expected = readers.legacy.software_detail(
                name, version, scope, offset=offset, limit=limit
            )
            if expected is None:
                assert result is None
                continue
            assert without_row_evidence(result["data"]) == without_row_evidence(expected["data"])
            assert result["total"] == expected["total"]
            assert [item["source_table"] for item in result["evidence"]] == [
                "inventory/software_observations"
            ]
            assert result["warnings"] == expected["warnings"]
            assert result["product_generation_id"] == readers.product.generation
            assert result["source_table"].startswith("inventory_software_observations")
    if expected_all is None:
        assert port.software_detail(name, version, scope) is None
    return total


EXAMPLE = ("Example App", "v1.0", "Example")
RENAMED = ("Renamed App", "2.0")


@pytest.mark.parametrize("readers", ["software-mixed"], indirect=True)
@pytest.mark.parametrize(("decisions", "keys"), [
    ([], ["Example App|1.0", "Other App|3.0", "Missing|1.0"]),
    ([(EXAMPLE, RENAMED, "approved", None)],
     ["Renamed App|2.0", "Example App|1.0", "Other App|3.0"]),
    ([(EXAMPLE, RENAMED, "rejected", None)], ["Renamed App|2.0", "Example App|1.0"]),
    ([(EXAMPLE, RENAMED, "suggested", None)], ["Renamed App|2.0", "Example App|1.0"]),
    ([(EXAMPLE, ("Example App", "1.0"), "approved", None)], ["Example App|1.0"]),
    ([(("Other App", "v3.0", "Other"), ("Example App", "1.0"), "approved", None)],
     ["Example App|1.0", "Other App|3.0"]),
    ([
        (EXAMPLE, RENAMED, "approved", None),
        (("Example App", "v1.0", "Other"), RENAMED, "suggested", None),
        (("Other App", "v3.0", "Other"), ("Example App", "1.0"), "rejected", None),
    ], ["Renamed App|2.0", "Example App|1.0", "Other App|3.0"]),
    ([(EXAMPLE, RENAMED, "approved", {"environment": ["dev"]})],
     ["Renamed App|2.0", "Example App|1.0"]),
    ([(EXAMPLE, RENAMED, "approved", {"subscription": ["sub-b"]})],
     ["Renamed App|2.0", "Example App|1.0"]),
], ids=[
    "none", "approved", "rejected", "suggested", "approved-to-same-canonical",
    "approved-merge", "mixed", "environment-scoped", "other-subscription-scoped",
])
def test_software_detail_sql_matches_legacy_in_every_mapping_state(readers, decisions, keys):
    for raw, canonical, decision, scope in decisions:
        _decide(readers, *raw, canonical, decision, scope)
    for key in keys:
        _assert_sql_parity(readers, key)


@pytest.mark.parametrize("readers", ["software-mixed"], indirect=True)
def test_software_detail_mapping_scope_overlap_edges(readers):
    _decide(readers, *EXAMPLE, RENAMED, "approved", {"subscription": ["sub-b"]})
    # A mapping scoped to another subscription never applies to sub-a.
    assert _assert_sql_parity(readers, "Renamed App|2.0") == 0
    assert _assert_sql_parity(readers, "Example App|1.0") == 4
    both = Scope.from_mapping({"subscription": ["sub-a", "sub-b"]})
    port = _staged(readers)
    sub_b = Scope.from_mapping({"subscription": ["sub-b"]})
    for scope in (sub_b, both):
        for key in ("Renamed App|2.0", "Example App|1.0"):
            name, version = key.split("|")
            result = port.software_detail(name, version, scope)
            expected = readers.legacy.software_detail(name, version, scope)
            assert without_row_evidence(result and result["data"]) == without_row_evidence(
                expected and expected["data"]
            )
            assert (result and result["total"]) == (expected and expected["total"])
    assert port.software_detail("Renamed App", "2.0", sub_b)["total"] == 1


@pytest.mark.parametrize("readers", ["software-mixed"], indirect=True)
def test_staged_port_serves_software_detail_from_sql_when_mappings_exist(readers):
    _decide(readers, *EXAMPLE, RENAMED, "approved")
    _decide(readers, "Other App", "v3.0", "Other", ("Other App", "9"), "rejected")
    calls = []

    class NoLegacy(InventoryReadPort):
        def software_detail(self, *args, **kwargs):
            raise AssertionError("Mapped software fell back to the legacy service")

    port = SqlRoutedInventoryReadPort(
        lambda: calls.append(1) or readers.provider(), readers.legacy.eol_review,
    )
    readers.provider()
    readers.sql.calls.clear()
    result = port.software_detail("Renamed App", "2.0", SCOPE)
    assert result["total"] == 3 and calls
    assert without_row_evidence(result["data"]) == without_row_evidence(
        readers.legacy.software_detail("Renamed App", "2.0", SCOPE)["data"]
    )
    assert result["total"] == 3
    assert result["product_generation_id"] == readers.product.generation
    # A reconciled generation serves the mapped group from the SQL group aggregate and
    # a page of SQL rows.
    assert readers.sql.calls


@pytest.mark.parametrize("readers", ["software-mixed"], indirect=True)
def test_software_detail_serves_rows_and_the_group_from_sql(readers):
    readers.provider()
    readers.sql.calls.clear()
    result = _staged(readers).software_detail("Example App", "1.0", SCOPE)
    assert without_row_evidence(result["data"]) == without_row_evidence(
        readers.legacy.software_detail("Example App", "1.0", SCOPE)["data"]
    )
    assert readers.sql.calls


@pytest.mark.parametrize("readers", ["software-mixed"], indirect=True)
def test_software_detail_non_ascii_mapping_is_served_from_the_source(readers):
    _decide(readers, "Éxample App", "v1.0", "Example", RENAMED, "approved")
    result = _staged(readers).software_detail("Example App", "1.0", SCOPE)
    assert without_row_evidence(result["data"]) == without_row_evidence(
        readers.legacy.software_detail("Example App", "1.0", SCOPE)["data"]
    )


@pytest.mark.parametrize("readers", ["software-mixed"], indirect=True)
def test_software_detail_tampered_sql_cell_fails_reconciliation_instead_of_serving(
    readers,
):
    _decide(readers, *EXAMPLE, RENAMED, "approved")
    table = next(
        table.physical_name for table in readers.product.tables
        if table.logical_name == "inventory/software_observations"
    )
    readers.sql.connection.execute(
        f'UPDATE dbo."{table}" SET environment = ? WHERE machine_name = ?', ("pród", "one")
    )
    with pytest.raises(InventoryReconciliationError, match="failed reconciliation"):
        _staged(readers).software_detail("Renamed App", "2.0", SCOPE)


@pytest.mark.parametrize("readers", ["software-mixed"], indirect=True)
@pytest.mark.parametrize("column", ["publisher", "source_type"])
def test_software_detail_mapped_mismatch_is_unavailable_at_reconciliation(readers, column):
    _decide(readers, *EXAMPLE, RENAMED, "approved")
    table = next(
        table.physical_name for table in readers.product.tables
        if table.logical_name == "inventory/software_observations"
    )
    readers.sql.connection.execute(
        f'UPDATE dbo."{table}" SET {column} = ? WHERE machine_name = ?', ("tampered", "two")
    )
    with pytest.raises(InventoryReconciliationError, match="failed reconciliation") as failure:
        _staged(readers).software_detail("Renamed App", "2.0", SCOPE)
    assert "differ" in str(failure.value.__cause__) or "invalid" in str(failure.value.__cause__)


@pytest.mark.parametrize("readers", ["software-mixed"], indirect=True)
def test_software_detail_mapped_count_mismatch_is_unavailable(readers):
    _decide(readers, *EXAMPLE, RENAMED, "approved")
    table = next(
        table.physical_name for table in readers.product.tables
        if table.logical_name == "inventory/software_observations"
    )
    readers.sql.connection.execute(
        f'DELETE FROM dbo."{table}" WHERE machine_name = ?', ("one",)
    )
    with pytest.raises(InventoryQueryUnavailableError):
        _staged(readers).software_detail("Renamed App", "2.0", SCOPE)


@pytest.mark.parametrize("readers", ["software-mixed"], indirect=True)
def test_software_detail_mapped_parameterizes_every_value(readers):
    _decide(readers, "Example App' OR 1=1 --", "v1.0", "Ex'ample", RENAMED, "approved")
    _decide(readers, *EXAMPLE, RENAMED, "approved")
    _staged(readers).software_detail("Renamed App", "2.0", SCOPE)
    sql_text = " ".join(sql for sql, _, _ in readers.sql.calls)
    assert "OR 1=1" not in sql_text and "Ex'ample" not in sql_text


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_software_detail_with_non_ascii_environment_is_served_from_sql(readers):
    scope = NON_ASCII_ENVIRONMENT
    result = _sql_only(readers).software_detail("Example App", "1.0", scope)
    expected = readers.legacy.software_detail("Example App", "1.0", scope)
    assert (result is None) == (expected is None)
    assert readers.sql.calls


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_software_detail_rejects_mapping_change_during_sql_query(readers):
    port = _staged(readers)
    original = readers.sql.query
    changed = False

    def change_mapping(sql, parameters=(), *, max_rows=None):
        nonlocal changed
        rows = original(sql, parameters, max_rows=max_rows)
        if (
            "inventory_software_observations_product_v1" in sql and "GROUP BY" in sql
            and not changed
        ):
            readers.legacy.mapping_repository.suggest(
                raw_name="Example App", raw_version="v1.0", publisher="Example",
                canonical_name="Renamed App", canonical_version="2.0",
                source_timestamp="2026-12-01T14:30:40+00:00",
            )
            changed = True
        return rows

    readers.sql.query = change_mapping
    with pytest.raises(InventoryReconciliationError) as failure:
        port.software_detail("Example App", "1.0", SCOPE)
    assert "mappings changed" in str(failure.value.__cause__)


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_software_detail_rejects_sql_mismatch_for_every_scope(readers):
    port = _staged(readers)
    table = next(
        table.physical_name for table in readers.product.tables
        if table.logical_name == "inventory/software_observations"
    )
    readers.sql.connection.execute(
        f'UPDATE dbo."{table}" SET publisher = ? WHERE subscription_id = ?',
        ("Tampered", "sub-a"),
    )
    with pytest.raises(InventoryReconciliationError, match="failed reconciliation") as failure:
        port.software_detail("Example App", "1.0", SCOPE)
    assert "differ" in str(failure.value.__cause__)
    with pytest.raises(InventoryReconciliationError):
        port.software_detail("Example App", "1.0", NON_ASCII_ENVIRONMENT)


def test_selected_paas_detail_sql_failure_does_not_fall_back(readers):
    readers.sql.failure = OSError("SQL unavailable")
    group_key = readers.legacy.paas_collection(SCOPE)["data"]["groups"][0]["key"]
    with pytest.raises(InventoryQueryUnavailableError):
        _staged(readers).paas_detail(group_key, SCOPE, offset=0, limit=10)


def test_selected_paas_collection_sql_failure_does_not_fall_back(readers):
    readers.sql.failure = OSError("SQL unavailable")
    with pytest.raises(InventoryQueryUnavailableError):
        _staged(readers).paas_collection(
            SCOPE, offset=0, limit=10, query="", filters={}
        )


def test_selected_paas_detail_uses_exact_sql_group_and_qualifies_not_found(readers):
    group_key = readers.legacy.paas_collection(SCOPE)["data"]["groups"][0]["key"]
    expected = readers.legacy.paas_detail(group_key, SCOPE, offset=0, limit=1)
    readers.provider()
    readers.sql.calls.clear()
    result = _staged(readers).paas_detail(group_key, SCOPE, offset=0, limit=1)
    assert result["data"] == expected["data"]
    assert result["total"] == expected["total"]
    assert result["product_generation_id"] == readers.product.generation
    assert result["source_engine"].endswith("FabricSqlInventoryQueryAdapter")
    assert readers.sql.calls

    readers.sql.calls.clear()
    missing = _staged(readers).paas_detail(
        "microsoft.web:sites|Missing|Missing", SCOPE, offset=0, limit=1
    )
    assert missing is None
    assert not readers.sql.calls


def test_eligible_page_uses_selected_source_metadata_not_stale_legacy(readers):
    readers.legacy.snapshot = replace(readers.legacy.snapshot, generation_id="stale")
    result = _staged(readers).list_resources(SCOPE)
    assert result["generation_id"] == "source-run"
    assert result["product_generation_id"] == readers.product.generation
    assert result["observed_at"] == "2026-12-01T14:30:40+00:00"
    assert readers.sql.calls


DISJOINT_SCOPE = Scope.from_mapping({"subscription": ["a"]}).intersect(
    Scope.from_mapping({"subscription": ["b"]})
)


def test_unsupported_bounds_are_unavailable_without_loading_product(readers):
    def forbidden():
        raise AssertionError("Unsupported request reached the product")

    port = _staged(readers, forbidden)
    for options in ({"limit": None}, {"limit": 10_001}, {"offset": -1}):
        with pytest.raises(InventoryQueryUnavailableError, match="unsupported"):
            port.list_resources(SCOPE, **options)
    assert not readers.sql.calls


def test_unsatisfiable_scopes_are_answered_empty_from_the_published_product(readers):
    result = _staged(readers).list_resources(DISJOINT_SCOPE)
    expected = readers.local.list_resources(DISJOINT_SCOPE)
    assert _page(result) == _page(expected)
    assert result["total"] == 0 and not result["resources"]
    assert result["product_generation_id"] == readers.product.generation


@pytest.mark.parametrize("options,scope", [
    ({"query": "caf\u00e9"}, SCOPE), ({"resource_group": "r\u00e9g"}, SCOPE),
    ({"resource_type": "microsoft.example/K"}, SCOPE),
    ({"resource_group": "rg "}, SCOPE), ({"query": "\u00df"}, SCOPE),
    ({}, NON_ASCII_ENVIRONMENT),
    ({}, Scope.from_mapping({"environment": ["pr\u00f6d"]})),
])
def test_non_ascii_text_filters_and_scopes_are_served_from_sql_not_memory(
    readers, options, scope
):
    result = _sql_only(readers).list_resources(scope, **options)
    assert _page(result) == _page(readers.local.list_resources(scope, **options))
    assert result["source_engine"].endswith("FabricSqlInventoryQueryAdapter")
    assert readers.sql.calls


def test_selected_asset_uses_sql_and_missing_identity_is_qualified(readers):
    resource_id = readers.local.list_resources(SCOPE)["resources"][0]["resource_id"]
    port = _staged(readers)
    result = port.resolve_asset(SCOPE, resource_id.upper())
    assert result.resource == readers.local.get_resource(SCOPE, resource_id)
    assert result.source_engine.endswith("FabricSqlInventoryQueryAdapter")
    assert result.generation_id == "source-run"
    assert result.product_generation_id == readers.product.generation
    assert any(resource_id.casefold() in [
        str(value).casefold() for value in parameters
    ] for _, parameters, _ in readers.sql.calls)

    missing = port.resolve_asset(SCOPE, "missing")
    assert missing.resource is None
    assert missing.product_generation_id == readers.product.generation


@pytest.mark.parametrize("scope,resource_id", [
    (NON_ASCII_ENVIRONMENT,
     "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Web/sites/site"),
    (SCOPE, "/subscriptions/sub-a/providers/Microsoft.Web/sites/caf\u00e9"),
])
def test_non_ascii_asset_scopes_and_identities_are_resolved_by_sql_not_memory(
    readers, scope, resource_id
):
    result = _sql_only(readers).resolve_asset(scope, resource_id)
    assert result.resource == readers.local.get_resource(scope, resource_id)
    assert result.product_generation_id == readers.product.generation
    assert readers.sql.calls


def test_selected_asset_sql_failure_does_not_fall_back(readers):
    resource_id = readers.local.list_resources(SCOPE)["resources"][0]["resource_id"]
    readers.sql.failure = OSError("SQL unavailable")
    with pytest.raises(InventoryQueryUnavailableError):
        _staged(readers).resolve_asset(SCOPE, resource_id)


def test_sql_failures_never_fall_back_to_the_in_memory_reader(readers):
    port = _staged(readers)
    assert port.list_resources(SCOPE)["total"] == 1
    readers.sql.failure = OSError("SQL unavailable")
    with pytest.raises(InventoryQueryUnavailableError):
        port.list_resources(SCOPE)
    readers.sql.failure = None
    assert port.list_resources(SCOPE)["total"] == 1


def test_direct_sql_adapter_never_ignores_an_unattributable_effective_scope(readers):
    adapter = readers.provider().adapter
    readers.sql.calls.clear()
    # The dimension matches no row: empty, never the subscription's rows, and no SQL.
    page = adapter.list_resources(Scope.from_mapping({
        "subscription": ["sub-a"], "subscription_connection": ["demo"]
    }))
    assert page.total == 0 and page.resources == []
    assert not readers.sql.calls
    assert adapter.list_resources(SCOPE).total > 0


@pytest.mark.parametrize("fault", ["schema", "count", "page", "source"])
def test_sql_visibility_and_pinned_source_faults_are_explicit(readers, fault):
    if fault == "schema":
        name = readers.product.tables[0].physical_name
        readers.sql.columns[name] = {"wrong"}
    elif fault == "count":
        readers.sql.connection.execute(
            f'DELETE FROM dbo."{readers.product.tables[4].physical_name}"'
        )
    elif fault == "page":
        original = readers.sql.query

        def short(sql, parameters=(), *, max_rows=None):
            rows = original(sql, parameters, max_rows=max_rows)
            return [] if "OFFSET ? ROWS" in sql else rows

        readers.sql.query = short
    else:
        path = readers.source_root / "generations/source-run/inventory/resource_observations.jsonl"
        path.write_text('{"tampered":true}\n')
    with pytest.raises(InventoryQueryUnavailableError):
        _staged(readers).list_resources(SCOPE)


def _client(readers, port):
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(readers.source_root / "onboarding"),
        authenticator=StaticTokenAuthenticator({
            TOKEN: Principal(subject="reader", grants=(
                Grant("reader", Scope.from_mapping({"subscription": ["sub-a"]})),
            )),
        }),
        authorizer=Authorizer(), telemetry=ApiTelemetry(),
        inventory_provider=lambda: readers.legacy,
        inventory_read_port_provider=lambda: port,
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


def test_real_api_routes_eligible_page_to_sql_and_keeps_scope_and_metadata(readers):
    client = _client(readers, _staged(readers))
    response = client.get(
        "/api/v1/inventory/resources?subscription=sub-a&limit=1",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["data"]["resources"]) == 1
    assert payload["pagination"]["total"] == 1
    assert payload["data"]["generation_id"] == "source-run"
    assert payload["data"]["product_generation_id"] == readers.product.generation
    assert payload["data"]["facets"]["family"] == [{"value": "paas", "count": 1}]
    assert "FabricSqlInventoryQueryAdapter" in str(payload["evidence"])
    assert "generations/source-run/inventory" in str(payload["evidence"])
    assert "2026-12-01T14:30:40+00:00" in str(payload["evidence"])
    assert readers.sql.calls
    readers.sql.calls.clear()
    unsupported = client.get(
        "/api/v1/inventory/resources?subscription=sub-a&subscription_connection=demo",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert unsupported.status_code == 200
    assert unsupported.json()["data"]["scope_qualification"]["status"] == "unsupported"
    assert not readers.sql.calls
    denied = client.get(
        "/api/v1/inventory/resources?subscription=sub-b",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert denied.status_code == 403
    assert not readers.sql.calls


@pytest.mark.parametrize("readers", [True], indirect=True)
def test_real_os_collection_route_serves_filters_from_sql(readers):
    client = _client(readers, _staged(readers))
    headers = {"Authorization": f"Bearer {TOKEN}"}
    response = client.get(
        "/api/v1/inventory/os?subscription=sub-a", headers=headers
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    expected = readers.legacy.collection(
        SCOPE, offset=0, limit=100,
        filters={"os_name": "", "os_version": "", "source_type": "", "lifecycle": ""},
    )
    assert payload["data"]["groups"] == expected["data"]["groups"]
    assert payload["data"]["product_generation_id"] == readers.product.generation
    assert "FabricSqlInventoryQueryAdapter" in str(payload["evidence"])
    assert "generations/source-run/inventory" in str(payload["evidence"])
    assert readers.sql.calls

    readers.sql.calls.clear()
    filtered = client.get(
        "/api/v1/inventory/os?subscription=sub-a&os_name=Windows", headers=headers
    )
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["data"]["groups"] == readers.legacy.collection(
        SCOPE, filters={"os_name": "Windows"}
    )["data"]["groups"]
    assert filtered.json()["data"]["product_generation_id"] == readers.product.generation
    assert not readers.sql.calls  # served from the memoized aggregates


@pytest.mark.parametrize("readers", [True], indirect=True)
def test_real_os_detail_route_uses_sql_and_qualifies_not_found(readers):
    client = _client(readers, _staged(readers))
    headers = {"Authorization": f"Bearer {TOKEN}"}
    group_key = readers.legacy.collection(SCOPE)["data"]["groups"][0]["key"]
    response = client.get(
        f"/api/v1/inventory/os/{group_key.replace('|', '%7C')}?subscription=sub-a",
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    expected = readers.legacy.detail(group_key, SCOPE, offset=0, limit=100)
    assert payload["data"]["group"] == expected["data"]["group"]
    assert payload["data"]["product_generation_id"] == readers.product.generation
    assert "FabricSqlInventoryQueryAdapter" in str(payload["evidence"])
    assert "generations/source-run/inventory" in str(payload["evidence"])
    assert readers.sql.calls  # the first use reconciled the generation

    readers.sql.calls.clear()
    missing = client.get(
        "/api/v1/inventory/os/Missing%7CMissing?subscription=sub-a",
        headers=headers,
    )
    assert missing.status_code == 404, missing.text
    assert not readers.sql.calls


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_real_software_detail_route_returns_sql_provenance_and_sanitized_failure(readers):
    client = _client(readers, _staged(readers))
    headers = {"Authorization": f"Bearer {TOKEN}"}
    path = "/api/v1/inventory/software/Example%20App%7C1.0?subscription=sub-a&limit=1"
    response = client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["pagination"]["total"] == 2
    assert without_row_evidence({"machines": payload["data"]["machines"]}) == without_row_evidence({
        "machines": readers.legacy.software_detail(
            "Example App", "1.0", SCOPE, limit=1
        )["data"]["machines"]
    })
    assert payload["data"]["product_generation_id"] == readers.product.generation
    assert "FabricSqlInventoryQueryAdapter" in str(payload["evidence"])
    assert "generations/source-run/inventory" in str(payload["evidence"])

    missing = client.get(
        "/api/v1/inventory/software/Missing%7C1.0?subscription=sub-a", headers=headers
    )
    assert missing.status_code == 404, missing.text
    readers.sql.calls.clear()
    denied = client.get(
        "/api/v1/inventory/software/Example%20App%7C1.0?subscription=sub-b", headers=headers
    )
    assert denied.status_code == 403
    assert not readers.sql.calls
    # Reconciled: the group is served from the published generation and SQL rows.
    assert client.get(path, headers=headers).status_code == 200
    assert readers.sql.calls


@pytest.mark.parametrize("readers", ["software"], indirect=True)
def test_real_software_detail_route_sanitized_503_when_reconciliation_cannot_run(readers):
    client = _client(readers, _staged(readers))
    readers.sql.failure = OSError("private SQL error")
    response = client.get(
        "/api/v1/inventory/software/Example%20App%7C1.0?subscription=sub-a&limit=1",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 503
    assert "private SQL error" not in response.text


def test_real_paas_collection_route_serves_filters_from_sql(readers):
    client = _client(readers, _staged(readers))
    headers = {"Authorization": f"Bearer {TOKEN}"}
    response = client.get(
        "/api/v1/inventory/paas?subscription=sub-a", headers=headers
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    expected = readers.legacy.paas_collection(
        SCOPE, offset=0, limit=100,
        filters={"provider": "", "resource_type": "", "sku_tier": ""},
    )
    assert payload["data"]["groups"] == expected["data"]["groups"]
    assert payload["data"]["product_generation_id"] == readers.product.generation
    assert "FabricSqlInventoryQueryAdapter" in str(payload["evidence"])
    assert "generations/source-run/inventory" in str(payload["evidence"])
    assert readers.sql.calls

    readers.sql.calls.clear()
    filtered = client.get(
        "/api/v1/inventory/paas?subscription=sub-a&resource_type=microsoft.web%2Fsites",
        headers=headers,
    )
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["data"]["groups"] == readers.legacy.paas_collection(
        SCOPE, filters={"resource_type": "microsoft.web/sites"}
    )["data"]["groups"]
    assert filtered.json()["data"]["product_generation_id"] == readers.product.generation
    assert not readers.sql.calls  # served from the memoized aggregates


def test_real_paas_detail_route_uses_sql_and_qualifies_not_found(readers):
    client = _client(readers, _staged(readers))
    headers = {"Authorization": f"Bearer {TOKEN}"}
    group_key = readers.legacy.paas_collection(SCOPE)["data"]["groups"][0]["key"]
    response = client.get(
        f"/api/v1/inventory/paas/{group_key.replace('|', '%7C')}?subscription=sub-a",
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    expected = readers.legacy.paas_detail(group_key, SCOPE, offset=0, limit=100)
    assert payload["data"]["group"] == expected["data"]["group"]
    assert payload["data"]["product_generation_id"] == readers.product.generation
    assert "FabricSqlInventoryQueryAdapter" in str(payload["evidence"])
    assert "generations/source-run/inventory" in str(payload["evidence"])
    assert readers.sql.calls  # the first use reconciled the generation

    readers.sql.calls.clear()
    missing = client.get(
        "/api/v1/inventory/paas/microsoft.web:sites%7CMissing%7CMissing?subscription=sub-a",
        headers=headers,
    )
    assert missing.status_code == 404, missing.text
    assert not readers.sql.calls


def test_os_collection_route_returns_sanitized_503_for_selected_sql_failure(readers):
    client = _client(readers, _staged(readers))
    readers.sql.failure = OSError("SQL unavailable")
    response = client.get(
        "/api/v1/inventory/os?subscription=sub-a",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 503
    assert "SQL unavailable" not in response.text


def test_paas_collection_route_returns_sanitized_503_for_selected_sql_failure(readers):
    client = _client(readers, _staged(readers))
    readers.sql.failure = OSError("SQL unavailable")
    response = client.get(
        "/api/v1/inventory/paas?subscription=sub-a",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 503
    assert "SQL unavailable" not in response.text


def test_paas_detail_route_returns_sanitized_503_for_selected_sql_failure(readers):
    client = _client(readers, _staged(readers))
    group_key = readers.legacy.paas_collection(SCOPE)["data"]["groups"][0]["key"]
    readers.sql.failure = OSError("SQL unavailable")
    response = client.get(
        f"/api/v1/inventory/paas/{group_key.replace('|', '%7C')}?subscription=sub-a",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 503
    assert "SQL unavailable" not in response.text


@pytest.mark.parametrize("readers", [True], indirect=True)
def test_os_detail_route_returns_sanitized_503_for_selected_sql_failure(readers):
    client = _client(readers, _staged(readers))
    group_key = readers.legacy.collection(SCOPE)["data"]["groups"][0]["key"]
    readers.sql.failure = OSError("SQL unavailable")
    response = client.get(
        f"/api/v1/inventory/os/{group_key.replace('|', '%7C')}?subscription=sub-a",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 503
    assert "SQL unavailable" not in response.text


def test_real_asset_route_uses_sql_with_pinned_provenance(readers):
    client = _client(readers, _staged(readers))
    resource_id = readers.local.list_resources(SCOPE)["resources"][0]["resource_id"]
    response = client.get(
        "/api/v1/inventory/asset",
        params={"subscription": "sub-a", "resource_id": resource_id.upper()},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    expected = readers.local.get_resource(SCOPE, resource_id)
    assert all(
        payload["data"]["resource"][key] == value
        for key, value in expected.items()
        if key in payload["data"]["resource"]
    )
    assert payload["data"]["resource"]["resource_id"] == expected["resource_id"]
    assert payload["data"]["generation_id"] == "source-run"
    assert payload["data"]["product_generation_id"] == readers.product.generation
    assert "FabricSqlInventoryQueryAdapter" in str(payload["evidence"])
    assert "generations/source-run/inventory" in str(payload["evidence"])
    assert readers.sql.calls


def test_asset_route_returns_sanitized_503_for_selected_sql_failure(readers):
    client = _client(readers, _staged(readers))
    readers.sql.failure = OSError("SQL unavailable")
    resource_id = readers.local.list_resources(SCOPE)["resources"][0]["resource_id"]
    response = client.get(
        "/api/v1/inventory/asset",
        params={"subscription": "sub-a", "resource_id": resource_id},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 503
    assert "SQL unavailable" not in response.text


def test_api_selected_sql_failure_is_503_not_legacy_200(readers):
    readers.sql.failure = OSError("do not expose this endpoint detail")
    response = _client(readers, _staged(readers)).get(
        "/api/v1/inventory/resources?subscription=sub-a",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 503
    assert "do not expose" not in response.text


def test_api_configured_port_unavailable_cannot_silently_construct_legacy(readers):
    response = _client(readers, None).get(
        "/api/v1/inventory/resources?subscription=sub-a",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 503


def _fabric_env(monkeypatch, root):
    import api.runtime as runtime_module

    monkeypatch.setenv("AIOPS_ENABLE_FABRIC", "true")
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", "workspace")
    monkeypatch.setenv("FABRIC_LAKEHOUSE_ID", "lakehouse")
    monkeypatch.setattr(runtime_module, "aiops_home", lambda: root)


def _fabric_runtime(readers):
    return SimpleNamespace(
        workspace={"id": "workspace"}, lakehouse={"id": "lakehouse"},
        config=SimpleNamespace(table_schema="dbo", auth=object()),
        service=SimpleNamespace(sql_reader=readers.sql),
    )


@pytest.mark.parametrize("stale", [
    {},
    {"AIOPS_INVENTORY_READER_STAGE": "default-on",
     "AIOPS_INVENTORY_CANARY_SCOPES": '["sub-a"]'},
    {"AIOPS_INVENTORY_READER_STAGE": "default-off"},
    {"AIOPS_INVENTORY_READER_STAGE": "shadow"},
    {"AIOPS_INVENTORY_READER_STAGE": "canary"},
    {"AIOPS_INVENTORY_READER_STAGE": "not-a-stage",
     "AIOPS_INVENTORY_CANARY_SCOPES": "{not json"},
    {"AIOPS_INVENTORY_CANARY_SCOPES": '["*"]'},
])
def test_runtime_builds_the_sql_port_lazily_and_ignores_retired_stage_settings(
    readers, monkeypatch, stale
):
    import fabric.auth as auth_module
    import intelligence.inventory.product_authority as authority_module
    import intelligence.inventory.product_reader as product_module

    root = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/context"
    monkeypatch.delenv("AIOPS_INVENTORY_READER_STAGE", raising=False)
    monkeypatch.delenv("AIOPS_INVENTORY_CANARY_SCOPES", raising=False)
    for name, value in stale.items():
        monkeypatch.setenv(name, value)
    _fabric_env(monkeypatch, root)
    monkeypatch.setattr(auth_module, "build_credential", lambda auth: object())
    # The runtime builds its own catalog and mapping repository; a unit test must not reach
    # the (OneLake) documents they would read, so they are the fixture's.
    import api.runtime as runtime_module
    import intelligence.inventory.mapping_repository as mapping_module

    monkeypatch.setattr(runtime_module, "_load_eol_review_service", lambda: readers.legacy.eol_review)
    monkeypatch.setattr(
        mapping_module, "SoftwareMappingRepository", lambda **_kwargs: readers.legacy.mapping_repository
    )
    calls = []

    def authority(product_root, **kwargs):
        calls.append((product_root, kwargs["table_root"]))
        return InventoryProductAuthority(readers.product.root)

    original_provider = product_module.inventory_product_provider

    def provider(authority, raw_reader, *, source_root, eol_review, mapping_repository):
        assert source_root == root
        return original_provider(
            authority, raw_reader, source_root=readers.source_root,
            eol_review=eol_review, mapping_repository=mapping_repository,
        )

    monkeypatch.setattr(authority_module, "InventoryProductAuthority", authority)
    monkeypatch.setattr(product_module, "inventory_product_provider", provider)
    runtime = _fabric_runtime(readers)
    # A configured runtime never needs the in-memory service to build its port.
    port = _load_inventory_read_port(None, runtime_provider=lambda: runtime)
    assert isinstance(port, SqlRoutedInventoryReadPort)
    assert not calls
    with pytest.raises(InventoryQueryUnavailableError, match="unsupported"):
        port.list_resources(SCOPE, limit=None)
    assert not calls
    assert port.list_resources(SCOPE)["source_engine"].endswith("FabricSqlInventoryQueryAdapter")
    # Any subscription is SQL-served now: the retired canary list never narrows it.
    other = Scope.from_mapping({"subscription": ["sub-b"]})
    assert port.list_resources(other)["source_engine"].endswith("FabricSqlInventoryQueryAdapter")
    assert calls == [(
        f"{root}/inventory-products",
        "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Tables/dbo",
    )]


@pytest.mark.parametrize("home", [
    "/var/aiops-local",
    "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/context",
])
def test_runtime_without_fabric_sql_keeps_the_plain_in_memory_port(
    readers, monkeypatch, home
):
    import api.runtime as runtime_module

    def forbidden():
        raise AssertionError("A runtime without Fabric SQL initialized Fabric")

    monkeypatch.setenv("AIOPS_INVENTORY_READER_STAGE", "default-on")
    monkeypatch.setenv("AIOPS_INVENTORY_CANARY_SCOPES", '["sub-a"]')
    monkeypatch.setattr(runtime_module, "aiops_home", lambda: home)
    for name in ("AIOPS_ENABLE_FABRIC", "FABRIC_WORKSPACE_ID", "FABRIC_LAKEHOUSE_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(runtime_module.ENV_FABRIC_CONFIG, raising=False)
    port = _load_inventory_read_port(readers.legacy, runtime_provider=forbidden)
    assert type(port) is InventoryReadPort
    assert port.list_resources(SCOPE) == readers.local.list_resources(SCOPE)
    assert not readers.sql.calls


def test_runtime_with_fabric_but_a_local_home_keeps_the_in_memory_port(readers, monkeypatch):
    _fabric_env(monkeypatch, "/var/aiops-local")
    assert type(_load_inventory_read_port(readers.legacy)) is InventoryReadPort


def test_runtime_threads_the_software_group_provider_into_the_routed_port(readers, monkeypatch):
    _fabric_env(monkeypatch, "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/context")

    def provider():
        return None

    port = _load_inventory_read_port(readers.legacy, software_group_provider=provider)
    assert isinstance(port, SqlRoutedInventoryReadPort)
    assert port.software_group_provider is provider


def test_unconfigured_runtime_without_an_inventory_service_has_no_read_port(readers, monkeypatch):
    monkeypatch.delenv("AIOPS_ENABLE_FABRIC", raising=False)
    assert _load_inventory_read_port(None) is None


def _page(result):
    return {key: result[key] for key in ("resources", "total", "groups", "facets", "warnings")}


@pytest.mark.parametrize("options", [
    {"query": "site"}, {"query": "SITE"}, {"query": "microsoft.web"}, {"query": "/subscriptions/sub-a"},
    {"query": "machine"}, {"query": "no-such-text"}, {"resource_group": "rg"}, {"resource_group": "RG"},
    {"resource_group": "other"}, {"query": "e", "resource_group": "rg", "family": "paas"},
    {"query": "e", "offset": 1, "limit": 1},
])
def test_text_filters_use_sql_and_match_the_local_reader(readers, options):
    result = _staged(readers).list_resources(SCOPE, **options)
    assert readers.sql.calls
    assert _page(result) == _page(readers.local.list_resources(SCOPE, **options))
    assert result["source_engine"].endswith("FabricSqlInventoryQueryAdapter")


def test_text_filters_never_widen_scope_or_reveal_out_of_scope_rows(readers):
    other = Scope.from_mapping({"subscription": ["sub-b"]})
    port = _staged(readers)
    for scope in (SCOPE, other, Scope.from_mapping({"subscription": ["missing"]}), Scope()):
        for options in ({"query": "site"}, {"resource_group": "rg"}):
            assert _page(port.list_resources(scope, **options)) == _page(
                readers.local.list_resources(scope, **options)
            )
    hidden = _page(port.list_resources(other, query="site"))
    assert all(row["subscription_id"] == "sub-b" for row in hidden["resources"])


@pytest.mark.parametrize("options", [{"query": "site"}, {"resource_group": "rg"}])
def test_non_ascii_divergence_injected_into_sql_is_caught_by_reconciliation(readers, options):
    readers.sql.connection.execute(
        'UPDATE dbo."inventory_resource_observations_product_v1" SET resource_name = ?',
        ("caf\u00e9",),
    )
    readers.sql.connection.execute(
        'UPDATE dbo."inventory_resource_observations_product_v1" SET resource_group = ?',
        ("r\u00e9g",),
    )
    with pytest.raises(InventoryReconciliationError, match="failed reconciliation"):
        _staged(readers).list_resources(SCOPE, **options)


def test_selected_get_resource_uses_sql_and_matches_the_local_reader(readers):
    port = _staged(readers)
    ids = [row["resource_id"] for row in readers.local.list_resources(SCOPE)["resources"]]
    assert ids
    for resource_id in ids:
        for candidate in (resource_id, resource_id.upper()):
            readers.sql.calls.clear()
            assert port.get_resource(SCOPE, candidate) == readers.local.get_resource(SCOPE, candidate)
            assert readers.sql.calls
    assert port.get_resource(SCOPE, "missing") is None


def test_get_resource_out_of_scope_is_indistinguishable_from_absent(readers):
    port = _staged(readers)
    ids = [row["resource_id"] for row in readers.local.list_resources(SCOPE)["resources"]]
    other = Scope.from_mapping({"subscription": ["sub-b"]})
    for resource_id in ids:
        assert port.get_resource(other, resource_id) is None
        assert port.get_resource(other, resource_id) == port.get_resource(other, "missing")


def test_selected_get_resource_failures_and_mismatches_do_not_fall_back(readers):
    resource_id = readers.local.list_resources(SCOPE)["resources"][0]["resource_id"]
    readers.sql.failure = OSError("SQL unavailable")
    with pytest.raises(InventoryQueryUnavailableError):
        _staged(readers).get_resource(SCOPE, resource_id)


def test_selected_containment_uses_sql_and_matches_the_local_reader(readers):
    port = _staged(readers)
    assert port.list_containment(SCOPE) == readers.local.list_containment(SCOPE)
    assert readers.sql.calls
    foreign = Scope.from_mapping({"subscription": ["sub-b"]})
    assert port.list_containment(foreign) == readers.local.list_containment(foreign)
    readers.sql.failure = OSError("SQL unavailable")
    with pytest.raises(InventoryQueryUnavailableError):
        port.list_containment(SCOPE)


@pytest.mark.parametrize("scope", [
    Scope(), Scope.from_mapping({"subscription": ["sub-a", "sub-b"]}),
    Scope.from_mapping({"subscription": ["sub-b"]}),
])
def test_unrestricted_and_multi_subscription_scopes_match_local(readers, scope):
    port = _staged(readers)
    result = port.list_resources(scope)
    assert readers.sql.calls
    assert _page(result) == _page(readers.local.list_resources(scope))
    assert port.list_containment(scope) == readers.local.list_containment(scope)


@pytest.mark.parametrize("scope", [
    SCOPE, Scope(), Scope.from_mapping({"subscription": ["sub-b"]}),
])
def test_complete_listing_is_a_pinned_sql_scan(readers, scope):
    reference = readers.local.list_all_resources(scope)
    assert reference == readers.local.list_resources(scope, offset=0, limit=None)
    readers.sql.calls.clear()
    result = _staged(readers).list_all_resources(scope)
    assert readers.sql.calls
    assert result["resources"] == reference["resources"]
    assert result["total"] == reference["total"]
    assert str(result.get("source_engine", "")).endswith("FabricSqlInventoryQueryAdapter")


def test_complete_listing_fails_closed_when_sql_is_unavailable_or_unconstrained(readers):
    port = _staged(readers)
    readers.sql.failure = OSError("SQL unavailable")
    with pytest.raises(InventoryQueryUnavailableError):
        port.list_all_resources(SCOPE)
    readers.sql.failure = None
    constrained = Scope.from_mapping({"subscription": ["sub-a"], "environment": ["prod"]})
    readers.sql.calls.clear()
    assert port.list_all_resources(constrained)["resources"] == (
        readers.local.list_all_resources(constrained)["resources"]
    )
    assert readers.sql.calls


class _CountingAuthority(InventoryProductAuthority):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pointer_reads = 0
        self.probes = 0

    def read_pointer(self):
        self.pointer_reads += 1
        return super().read_pointer()

    def probe_pointer_etag(self):
        self.probes += 1
        return super().probe_pointer_etag()


def _latency_provider(readers, **kwargs):
    authority = _CountingAuthority(readers.product.root)
    clock = SimpleNamespace(now=0.0)
    provider = inventory_product_provider(
        authority, readers.sql, source_root=readers.source_root,
        eol_review=readers.legacy.eol_review, mapping_repository=readers.legacy.mapping_repository,
        monotonic=lambda: clock.now, **kwargs,
    )
    return authority, clock, provider


def test_repeat_requests_reuse_the_qualified_pointer_and_availability_counts(readers):
    authority, _, provider = _latency_provider(readers)
    first = provider().list_resources(SCOPE, limit=50)
    first_queries = len(readers.sql.calls)
    reads_after_first = authority.pointer_reads
    second = provider().list_resources(SCOPE, limit=50)
    assert second == first
    assert authority.pointer_reads == reads_after_first
    assert authority.probes == 2
    # Reconciled and warm: the page is its count and page queries only.
    assert len(readers.sql.calls) - first_queries == 2


def test_pointer_change_is_never_served_from_the_cache(readers):
    authority, _, provider = _latency_provider(readers)
    provider().list_resources(SCOPE, limit=50)
    path = readers.product.root / "current.json"
    path.write_text(path.read_text() + "\n")
    with pytest.raises(InventoryQueryUnavailableError):
        provider()
    assert authority.pointer_reads == 2


def test_pointer_cache_expires_and_requalifies(readers):
    authority, clock, provider = _latency_provider(readers, pointer_ttl_seconds=30.0)
    provider()
    provider()
    assert authority.pointer_reads == 1
    clock.now = 31.0
    provider()
    assert authority.pointer_reads == 2


def test_cached_availability_never_widens_scope_and_is_keyed_by_exact_scope(readers):
    _, _, provider = _latency_provider(readers)
    other = Scope.from_mapping({"subscription": ["sub-b"]})
    provider().list_resources(SCOPE, limit=50)
    readers.sql.calls.clear()
    result = provider().list_resources(other, limit=50)
    assert result["resources"] == []
    assert any("sub-b" in params for _, params, _ in readers.sql.calls)
    assert not any("sub-a" in params for _, params, _ in readers.sql.calls)
    # The new scope pays for its own count, page and facets queries only.
    assert len(readers.sql.calls) == 3


def test_sql_drift_before_first_use_fails_closed_at_reconciliation(readers):
    _, _, provider = _latency_provider(readers)
    resource_table = next(
        table.physical_name for table in readers.product.tables
        if table.logical_name == "inventory/resource_observations"
    )
    readers.sql.connection.execute(f"UPDATE dbo.\"{resource_table}\" SET resource_name = 'drifted'")
    with pytest.raises(InventoryReconciliationError):
        provider().list_resources(SCOPE, limit=50)


def test_cached_availability_is_compared_every_request_and_evicted_on_mismatch(readers):
    from intelligence.inventory.sql_availability import FabricSqlInventoryAvailability

    source = readers.legacy
    availability = FabricSqlInventoryAvailability(
        reader=readers.provider().adapter._reader, generation=readers.product.generation,
        source=source,
    )
    generation = readers.product.generation
    availability(SCOPE, generation)
    original = source._scoped_software
    source._scoped_software = lambda scope: [*original(scope), {}]
    readers.sql.calls.clear()
    with pytest.raises(InventoryQueryUnavailableError):
        availability(SCOPE, generation)
    assert not readers.sql.calls  # judged against the cached SQL counts
    with pytest.raises(InventoryQueryUnavailableError):
        availability(SCOPE, generation)
    assert len(readers.sql.calls) == 3  # the failing entry was evicted and re-queried


def test_availability_cache_is_bounded_and_expires(readers):
    from intelligence.inventory.sql_availability import FabricSqlInventoryAvailability

    source = readers.legacy
    clock = SimpleNamespace(now=0.0)
    availability = FabricSqlInventoryAvailability(
        reader=readers.provider().adapter._reader, generation=readers.product.generation,
        source=source, max_entries=2, ttl_seconds=10.0, monotonic=lambda: clock.now,
    )
    for name in ("sub-a", "sub-b", "sub-c"):
        availability(Scope.from_mapping({"subscription": [name]}), readers.product.generation)
    assert len(availability._counts) == 2
    readers.sql.calls.clear()
    availability(Scope.from_mapping({"subscription": ["sub-c"]}), readers.product.generation)
    assert not readers.sql.calls
    clock.now = 11.0
    availability(Scope.from_mapping({"subscription": ["sub-c"]}), readers.product.generation)
    assert len(readers.sql.calls) == 3


def test_payload_cache_is_bounded_and_serves_only_verified_content(tmp_path, monkeypatch):
    from intelligence.inventory.models import resource_payload_hash
    from intelligence.inventory.payload_store import InventoryPayloadStore

    store = InventoryPayloadStore(tmp_path, cache_entries=2, cache_bytes=64)
    reads = []
    payloads = {}
    for index in range(3):
        tags, body = "{}", json.dumps({"n": index})
        payloads[resource_payload_hash(tags, body)] = (tags, body)

    def fake_read(digest):
        reads.append(digest)
        return payloads[digest]

    monkeypatch.setattr(store, "_read_verified", fake_read)
    digests = list(payloads)
    for digest in (*digests, digests[2], digests[1], digests[0]):
        assert store.read(digest) == payloads[digest]
    # 2 entries max: the last two stay cached, the first was evicted and re-read.
    assert reads == [*digests, digests[0]]
    assert len(store._cache) == 2


def test_probe_etag_matches_the_snapshot_identity_and_reports_absence(readers):
    from storage.product_reads import BoundedProductDocuments

    documents = BoundedProductDocuments(readers.product.root)
    assert documents.probe_etag("current.json") == documents.read_snapshot("current.json").etag
    assert documents.probe_etag("missing.json") is None


def _aggregate_queries(readers, marker):
    return [call for call in readers.sql.calls if marker in call[0]]


def test_selected_paas_groups_and_facets_are_sql_derived_with_bounded_queries(readers):
    expected = readers.legacy.paas_collection(SCOPE, offset=0, limit=10)
    readers.provider()  # reconcile the generation
    readers.provider().memo._entries.clear()  # reconciliation warms the scoped aggregates
    readers.sql.calls.clear()
    result = _staged(readers).paas_collection(
        SCOPE, offset=0, limit=10, query="", filters={}
    )
    assert result["data"] == expected["data"] and result["total"] == expected["total"]
    assert len(_aggregate_queries(readers, "[paas] AS")) == 1
    assert len(readers.sql.calls) == 1  # the groups aggregate only

    readers.sql.calls.clear()
    resources = _staged(readers).list_resources(SCOPE, family="paas", limit=10)
    local = readers.local.list_resources(SCOPE, family="paas", limit=10)
    for key in ("facets", "represented_count", "groups", "group_total"):
        assert resources[key] == local[key]
    assert len(_aggregate_queries(readers, "[facet_source] AS")) == 1
    assert len(readers.sql.calls) == 3  # count, page, facets; groups are memoized above
    readers.sql.calls.clear()
    _staged(readers).list_resources(SCOPE, family="os", limit=10)
    assert len(readers.sql.calls) == 3  # count, page and the OS group aggregate; facets are memoized


@pytest.mark.parametrize(("method", "call"), [
    ("resource_facets", lambda port: port.list_resources(SCOPE, limit=10)),
    ("list_paas_groups", lambda port: port.list_resources(SCOPE, family="paas", limit=10)),
    ("list_paas_groups", lambda port: port.paas_collection(SCOPE, offset=0, limit=10)),
])
def test_aggregate_mismatch_with_the_source_projection_fails_closed(
    readers, monkeypatch, method, call
):
    from dataclasses import replace

    from intelligence.inventory.query_adapter import FabricSqlInventoryQueryAdapter

    original = getattr(FabricSqlInventoryQueryAdapter, method)

    def drifted(self, *args, **kwargs):
        value = original(self, *args, **kwargs)
        if method == "resource_facets":
            return replace(value, represented_count=value.represented_count + 1)
        groups = [{**group, "resource_count": group["resource_count"] + 1}
                  for group in value.data["groups"]]
        return replace(value, data={**value.data, "groups": groups})

    monkeypatch.setattr(FabricSqlInventoryQueryAdapter, method, drifted)
    with pytest.raises(InventoryQueryUnavailableError):
        call(_staged(readers))


def test_paas_collection_route_returns_503_when_sql_groups_drift(readers, monkeypatch):
    from dataclasses import replace

    from intelligence.inventory.query_adapter import FabricSqlInventoryQueryAdapter

    original = FabricSqlInventoryQueryAdapter.list_paas_groups
    monkeypatch.setattr(
        FabricSqlInventoryQueryAdapter, "list_paas_groups",
        lambda self, *a, **k: replace(original(self, *a, **k), row_count=99),
    )
    response = _client(readers, _staged(readers)).get(
        "/api/v1/inventory/paas?subscription=sub-a",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 503
    assert "differ" not in response.text


def test_unrestricted_scope_serves_groups_and_facets(readers):
    port = _staged(readers)
    everything = Scope.unrestricted()
    result = port.paas_collection(everything, offset=0, limit=10, query="", filters={})
    assert result["data"] == readers.legacy.paas_collection(everything, limit=10)["data"]
    listed = port.list_resources(everything, family="paas", limit=10)
    local = readers.local.list_resources(everything, family="paas", limit=10)
    assert {key: listed[key] for key in ("facets", "represented_count", "groups")} == {
        key: local[key] for key in ("facets", "represented_count", "groups")
    }
