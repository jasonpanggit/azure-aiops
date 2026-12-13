"""A small multi-subscription, multi-environment estate for scope characterization.

The same rows feed the in-memory ``InventoryService`` and the SQLite-backed SQL
product, so both implementations answer over identical data.
"""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pyarrow as pa
import pytest
from deltalake import write_deltalake
from test_inventory_product_read_foundation import _manifest, _write
from test_inventory_sql_routing import SqliteInventoryReader

from api.scope import Scope
from fabric.product_manifest import ProductTable
from intelligence.inventory.models import resource_payload_hash
from intelligence.inventory.product_authority import InventoryProductAuthority
from intelligence.inventory.product_reader import inventory_product_provider
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService
from storage.datasets import DatasetStore

SUB_1 = "11111111-1111-1111-1111-111111111111"
SUB_2 = "22222222-2222-2222-2222-222222222222"
OBSERVED_AT = "2026-12-01T14:30:40+00:00"
RUN = "source-run"
QUERY_VERSION = "inventory-main-v1"


def arm(subscription: str, group: str, provider_type: str, name: str) -> str:
    return f"/subscriptions/{subscription}/resourceGroups/{group}/providers/{provider_type}/{name}"


VM_PROD = arm("sub-a", "rg-1", "Microsoft.Compute/virtualMachines", "vm-prod")
VM_DEV = arm("sub-a", "rg-1", "Microsoft.Compute/virtualMachines", "vm-dev")
VM_CAPS = arm("sub-a", "rg-2", "Microsoft.Compute/virtualMachines", "vm-caps")
VM_UNKNOWN = arm("sub-a", "rg-2", "Microsoft.Compute/virtualMachines", "vm-unknown")
VM_B = arm("sub-b", "rg-3", "Microsoft.Compute/virtualMachines", "vm-b")
SITE_A = arm("sub-a", "rg-1", "Microsoft.Web/sites", "site-a")
SQL_A = arm("sub-a", "rg-2", "Microsoft.Sql/servers", "sql-a")
SITE_B = arm("sub-b", "rg-3", "Microsoft.Web/sites", "site-b")

# (resource id, environment as published, os name, os version, source type)
OS_ROWS = (
    (VM_PROD, "prod", "Windows Server", "2022", "azure_vm"),
    (VM_DEV, "dev", "Windows Server", "2022", "azure_vm"),
    (VM_CAPS, "PROD", "Ubuntu", "22.04", "arc"),
    (VM_UNKNOWN, "Unknown", "Ubuntu", "22.04", "arc"),
    (VM_B, "prod", "Windows Server", "2022", "azure_vm"),
)
# (resource id, resource type, tags): PaaS tags carry attribution that inventory ignores.
PAAS_ROWS = (
    (SITE_A, "microsoft.web/sites", {"environment": "prod", "business_service": "payroll"}),
    (SQL_A, "microsoft.sql/servers", {"environment": "dev"}),
    (SITE_B, "microsoft.web/sites", {"environment": "prod", "business_service": "payroll"}),
)
# (subscription, machine, environment)
SOFTWARE_ROWS = (
    ("sub-a", "vm-prod", "prod"),
    ("sub-a", "vm-dev", "dev"),
    ("sub-b", "vm-b", "prod"),
)
SOFTWARE_KEY = "Example App|1.0"
OS_KEY = "Windows Server|2022"
UBUNTU_KEY = "Ubuntu|22.04"
PAAS_KEY = "microsoft.web:sites|Unknown|Unknown"
SQL_KEY = "microsoft.sql:servers|Unknown|Unknown"


def _blank(schema: pa.Schema) -> dict:
    return {
        field.name: (
            "" if pa.types.is_string(field.type)
            else False if pa.types.is_boolean(field.type)
            else None
        )
        for field in schema
    }


def _os_row(table, generation, resource_id, environment, os_name, os_version, source_type):
    subscription = resource_id.split("/")[2]
    row = _blank(table.schema)
    row.update(
        product_generation_id=generation, subscription_scope_key=subscription,
        resource_id=resource_id, machine_name=resource_id.rsplit("/", 1)[1],
        subscription_id=subscription, source_type=source_type,
        resource_group=resource_id.split("/")[4], environment=environment,
        source_status="ready", observed_at=OBSERVED_AT, os_name=os_name,
        os_version=os_version, query_version=QUERY_VERSION,
    )
    return row


def _paas_row(table, generation, root, resource_id, resource_type, tags):
    subscription = resource_id.split("/")[2]
    row = _blank(table.schema)
    row.update(
        product_generation_id=generation, subscription_scope_key=subscription,
        subscription_id=subscription, resource_id=resource_id,
        resource_name=resource_id.rsplit("/", 1)[1], resource_type=resource_type,
        resource_group=resource_id.split("/")[4], family="paas", location="eastus",
        tags_json=json.dumps(tags), provider_payload_json="{}", observed_at=OBSERVED_AT,
        ingestion_run_id=RUN, query_version=QUERY_VERSION, source_type="arg",
        source_table="Resources", tenant_id="tenant",
    )
    row["resource_payload_hash"] = resource_payload_hash(row["tags_json"], row["provider_payload_json"])
    _write(root, f"payloads/{row['resource_payload_hash']}.json", {
        "tags_json": row["tags_json"], "provider_payload_json": row["provider_payload_json"],
    })
    return row


def _software_row(table, generation, subscription, machine, environment):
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
        product_generation_id=generation, subscription_scope_key=subscription,
        subscription_id=subscription, software_name="Example App", software_version="1.0",
        canonical_name="Example App", canonical_version="1.0",
        canonical_identity=SOFTWARE_KEY, raw_software_name="Example App",
        raw_software_version="v1.0",
        resource_id=f"/subscriptions/{subscription}/machines/{machine}",
        machine_name=machine, computer=machine, source_computer_id=machine,
        source_type="arc", join_status="linked", resource_join_status="linked",
        resource_group="rg", environment=environment, publisher="Example",
        observed_at=OBSERVED_AT, time_generated=OBSERVED_AT,
        raw_identity={"name": "Example App", "version": "v1.0"},
        evidence=[{
            "source_engine": "logs", "source_table": "ConfigurationData",
            "observed_at": OBSERVED_AT, "source_id": machine, "query_version": "v1",
        }],
        mapping_provenance=None,
    )
    return row


def _built(builder, table, generation, root, item):
    """An estate item is a tuple of row arguments or a ``(table, generation, root)`` builder."""
    return item(table, generation, root) if callable(item) else builder(*item)


def build_readers(product, tmp_path, *, os_rows=None, paas_rows=None, software_rows=None):
    """Replace the foundation product rows with the scope estate and wire both ports."""
    # Resolved here, not as defaults, so a test may replace the module's rows.
    os_rows = OS_ROWS if os_rows is None else os_rows
    paas_rows = PAAS_ROWS if paas_rows is None else paas_rows
    software_rows = SOFTWARE_ROWS if software_rows is None else software_rows
    generation, root = product.generation, product.root
    tables = []
    for table in product.tables:
        rows = []
        if table.logical_name == "inventory/os_observations":
            rows = [
                _built(lambda *a, t=table: _os_row(t, generation, *a), table, generation, root, item)
                for item in os_rows
            ]
        elif table.logical_name == "inventory/resource_observations":
            rows = [
                _built(lambda *a, t=table: _paas_row(t, generation, root, *a), table, generation, root, item)
                for item in paas_rows
            ]
        elif table.logical_name == "inventory/software_observations":
            rows = [
                _built(lambda *a, t=table: _software_row(t, generation, *a), table, generation, root, item)
                for item in software_rows
            ]
        replacement = ProductTable.from_rows(
            logical_name=table.logical_name, physical_name=table.physical_name,
            schema=table.schema, rows=rows or table.rows(),
        )
        tables.append(replacement)
        write_deltalake(
            str(root / "tables" / table.physical_name),
            pa.Table.from_pylist(replacement.rows(), schema=table.schema), mode="overwrite",
        )
    product.tables = tables
    product.manifest = replace(product.manifest, tables=tuple(
        replace(entry, content_hash=table.content_hash, row_count=len(table.canonical_rows))
        for entry, table in zip(product.manifest.tables, tables, strict=True)
    ))
    product.manifest = replace(product.manifest, product_hash=product.manifest.computed_hash())
    _manifest(root, product.manifest)
    receipt = json.loads((root / product.receipt).read_text())
    _write(root, product.receipt, {**receipt, "product_hash": product.manifest.product_hash})
    source_root = tmp_path / "source"
    store = DatasetStore(source_root)
    store.publish(
        {
            table.logical_name: [
                {key: value for key, value in row.items()
                 if key not in {"product_generation_id", "subscription_scope_key",
                                "resource_payload_hash"}}
                for row in table.rows()
            ]
            for table in tables
        },
        {},
        {"runId": RUN, "status": "completed", "queryVersion": QUERY_VERSION,
         "startedAt": OBSERVED_AT},
        ontology={},
    )
    legacy = InventoryService.from_store(store)
    assert legacy is not None
    sql = SqliteInventoryReader(tables)
    provider = inventory_product_provider(
        InventoryProductAuthority(root), sql, source_root=source_root,
        eol_review=legacy.eol_review, mapping_repository=legacy.mapping_repository,
    )
    return SimpleNamespace(
        legacy=legacy, local=InventoryReadPort(legacy), sql=sql, provider=provider,
        product=product, source_root=source_root,
    )


def short(resource_id: str) -> str:
    return resource_id.rsplit("/", 1)[1]


def observe(port, software, scope) -> dict:
    """Summarize every port outcome that depends on scope, independent of generation ids."""
    resources = port.list_resources(scope)
    os_page, paas_page = port.os_collection(scope), port.paas_collection(scope)
    groups = software.software_collection(scope)
    aggregates = port.narrative(scope).aggregates
    detail = {
        "os": port.os_detail(OS_KEY, scope), "ubuntu": port.os_detail(UBUNTU_KEY, scope),
        "paas": port.paas_detail(PAAS_KEY, scope), "sql": port.paas_detail(SQL_KEY, scope),
        "software": port.software_detail("Example App", "1.0", scope),
    }
    review = port.os_lifecycle_review(OS_KEY, scope)
    return {
        "resources": sorted(short(row["resource_id"]) for row in resources["resources"]),
        "total": resources["total"],
        "family_facets": {i["value"]: i["count"] for i in resources["facets"]["family"]},
        "warnings": resources["warnings"],
        "scope_qualification": resources["scope_qualification"],
        "os_groups": {g["key"]: g["machine_count"] for g in os_page["data"]["groups"]},
        "paas_groups": {g["key"]: g["resource_count"] for g in paas_page["data"]["groups"]},
        "software_groups": {g["key"]: g["install_count"] for g in groups["data"]["groups"]},
        "details": {
            name: None if result is None else sorted(
                short(row["resource_id"]) for row in result["data"].get(
                    "resources", result["data"].get("machines", result["data"].get("installations", []))
                )
            )
            for name, result in detail.items()
        },
        "narrative": [
            aggregates["os_machine_count"], aggregates["software_install_count"],
            aggregates["paas_resource_count"],
        ],
        "export": sorted(short(row["resource_id"]) for row in port.export_rows(scope).rows),
        "lifecycle_review": None if review is None else review.review["normalized_os_key"],
    }


# Request scopes as parsed by the API: blank values are dropped, text is casefolded.
SCOPES: dict[str, dict[str, list[str]]] = {
    "unrestricted": {},
    "blank-only": {"subscription": ["", "  "]},
    "mixed-blank": {"subscription": ["", "sub-a"]},
    "sub-a": {"subscription": ["sub-a"]},
    "sub-a-padded-upper": {"subscription": ["  SUB-A "]},
    "sub-b": {"subscription": ["sub-b"]},
    "sub-absent": {"subscription": ["sub-z"]},
    "sub-a-or-b": {"subscription": ["sub-a", "sub-b"]},
    "sub-a-or-absent": {"subscription": ["sub-a", "sub-z"]},
    "env-prod": {"environment": ["prod"]},
    "env-dev": {"environment": ["dev"]},
    "env-padded-upper": {"environment": [" PROD "]},
    "env-unknown": {"environment": ["unknown"]},
    "env-absent": {"environment": ["staging"]},
    "env-prod-or-dev": {"environment": ["prod", "dev"]},
    "business-service": {"business_service": ["payroll"]},
    "connection": {"subscription_connection": ["demo"]},
    "application": {"application": ["web"]},
    "owner": {"owner": ["finance"]},
    "support-team": {"support_team": ["ops"]},
    "region": {"region": ["eastus"]},
    "criticality": {"criticality": ["high"]},
    "sub-a-env-prod": {"subscription": ["sub-a"], "environment": ["prod"]},
    "sub-a-env-dev": {"subscription": ["sub-a"], "environment": ["dev"]},
    "sub-b-env-dev": {"subscription": ["sub-b"], "environment": ["dev"]},
    "sub-a-env-prod-or-dev": {"subscription": ["sub-a"], "environment": ["prod", "dev"]},
    "sub-a-or-b-env-prod": {"subscription": ["sub-a", "sub-b"], "environment": ["prod"]},
    "sub-a-business-service": {"subscription": ["sub-a"], "business_service": ["payroll"]},
    "sub-a-connection": {"subscription": ["sub-a"], "subscription_connection": ["demo"]},
    "env-business-service": {"environment": ["prod"], "business_service": ["payroll"]},
}

SQL_SERVED = frozenset(SCOPES)
DISJOINT = {
    "disjoint-subscription": (
        {"subscription": ["sub-a"]}, {"subscription": ["sub-b"]},
    ),
    "disjoint-subscription-with-env": (
        {"subscription": ["sub-a"]}, {"subscription": ["sub-b"], "environment": ["prod"]},
    ),
}
SCOPE_NAMES = (*SCOPES, *DISJOINT)


def scope_for(name: str) -> Scope:
    """Build a request scope; disjoint names are the sentinel a failed intersection yields."""
    if name in DISJOINT:
        left, right = DISJOINT[name]
        return Scope.from_mapping(left).intersect(Scope.from_mapping(right))
    return Scope.from_mapping(SCOPES[name])


@pytest.fixture
def estate(product, tmp_path):
    """Both inventory implementations over the same rows; request ``product`` for it to resolve."""
    return build_readers(product, tmp_path)
