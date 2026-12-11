"""Route-level harness for the inventory scope characterization tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi.testclient import TestClient
from inventory_scope_scenario import (
    OS_KEY,
    PAAS_KEY,
    RUN,
    SITE_A,
    SOFTWARE_KEY,
    SUB_1,
    VM_B,
    VM_PROD,
    short,
)

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.rbac import Authorizer, Grant, Principal
from api.scope import Scope
from api.telemetry import ApiTelemetry
from intelligence.inventory.exports import InventoryExportStore
from intelligence.inventory.mapping_service import MappingReadService
from onboarding.service import SubscriptionOnboardingService
from storage.onelake_documents import OneLakeDocumentStore

API = "/api/v1/inventory"
MISSING_ASSET = "/subscriptions/sub-a/resourceGroups/rg-9/providers/Microsoft.Compute/virtualMachines/nope"


def scoped(**dimensions: list[str]) -> Scope:
    return Scope.from_mapping(dimensions)


# Bearer token -> principal. Each models one RBAC situation for the read action.
PRINCIPALS: dict[str, Principal] = {
    "admin": Principal(subject="admin", grants=(Grant("admin"),)),
    "reader-unrestricted": Principal(subject="reader-unrestricted", grants=(Grant("reader"),)),
    "reader-sub-a": Principal(
        subject="reader-sub-a", grants=(Grant("reader", scoped(subscription=["sub-a"])),)
    ),
    "reader-business-service": Principal(
        subject="reader-bs", grants=(Grant("reader", scoped(business_service=["payroll"])),)
    ),
    "reader-sub-a-and-business-service": Principal(
        subject="reader-both", grants=(
            Grant("reader", scoped(subscription=["sub-a"], business_service=["payroll"])),
        ),
    ),
    "reader-component-subscription": Principal(
        subject="reader-component-sub", grants=(Grant("reader", scoped(subscription=[SUB_1])),)
    ),
    "reader-incompatible": Principal(
        subject="reader-incompatible", grants=(Grant("reader", scoped(subscription=["sub-z"])),)
    ),
    "reader-two-shapes": Principal(
        subject="reader-two-shapes", grants=(
            Grant("reader", scoped(subscription=["sub-a"])),
            Grant("reader", scoped(business_service=["payroll"])),
        ),
    ),
}


def _token(principal: str) -> str:
    return f"scope-characterization-{principal}"


def headers(principal: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(principal)}"}


def build_client(
    readers, port, *, export_root=None, mapping_repository=None, provider=None
) -> TestClient:
    mapping = (
        (lambda: MappingReadService(mapping_repository)) if mapping_repository is not None else None
    )
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(readers.source_root / "onboarding"),
        authenticator=StaticTokenAuthenticator({_token(name): who for name, who in PRINCIPALS.items()}),
        authorizer=Authorizer(), telemetry=ApiTelemetry(),
        inventory_provider=provider or (lambda: readers.legacy),
        inventory_read_port_provider=lambda: port,
        inventory_export_store=(
            InventoryExportStore(OneLakeDocumentStore(export_root)) if export_root else None
        ),
        software_mapping_provider=mapping,
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


def query(scope_values: Mapping[str, list[str]]) -> list[tuple[str, str]]:
    return [(dimension, value) for dimension, values in scope_values.items() for value in values]


# name -> (method, path, extra params, JSON body)
ROUTES: dict[str, tuple[str, str, dict[str, Any], dict[str, Any] | None]] = {
    "resources": ("get", f"{API}/resources", {}, None),
    "asset-vm-prod": ("get", f"{API}/asset", {"resource_id": VM_PROD}, None),
    "asset-site-a": ("get", f"{API}/asset", {"resource_id": SITE_A}, None),
    "asset-vm-b": ("get", f"{API}/asset", {"resource_id": VM_B}, None),
    "asset-absent": ("get", f"{API}/asset", {"resource_id": MISSING_ASSET}, None),
    "os": ("get", f"{API}/os", {}, None),
    "os-detail": ("get", f"{API}/os/{OS_KEY}", {}, None),
    "os-detail-absent": ("get", f"{API}/os/Nope|0", {}, None),
    "os-lifecycle": ("get", f"{API}/os/{OS_KEY}/lifecycle", {}, None),
    "paas": ("get", f"{API}/paas", {}, None),
    "paas-detail": ("get", f"{API}/paas/{PAAS_KEY}", {}, None),
    "paas-detail-absent": ("get", f"{API}/paas/microsoft.none:none|Unknown|Unknown", {}, None),
    "software": ("get", f"{API}/software", {}, None),
    "software-detail": ("get", f"{API}/software/{SOFTWARE_KEY}", {}, None),
    "software-detail-absent": ("get", f"{API}/software/Nope|0", {}, None),
    "narrative": ("get", f"{API}/narrative", {}, None),
    "export-create": ("post", f"{API}/exports", {}, {"expected_generation_id": RUN}),
    "mappings": ("get", f"{API}/software/mappings", {}, None),
}


def _names(rows: Any) -> list[str]:
    return sorted(short(row["resource_id"]) for row in rows)


def shape(name: str, response) -> dict[str, Any]:
    """Reduce a response to the outcome fields a migration must preserve."""
    body = response.json()
    if response.status_code >= 400:
        error = body["error"]
        return {
            "status": response.status_code, "code": error["code"], "message": error["message"],
            "details": {k: v for k, v in (error.get("details") or {}).items() if k != "correlation_id"},
        }
    data = body["data"]
    outcome: dict[str, Any] = {
        "status": response.status_code, "scope": body["scope"],
        "warnings": body.get("warnings", []),
    }
    if "pagination" in body:
        outcome["total"] = body["pagination"]["total"]
    if name == "resources":
        outcome["names"] = _names(data["resources"])
        outcome["scope_qualification"] = data["scope_qualification"]
        outcome["requested_scope"] = data["requested_scope"]
        outcome["facets"] = {k: {i["value"]: i["count"] for i in v} for k, v in data["facets"].items()}
        outcome["represented_count"] = data["represented_count"]
        outcome["family_availability"] = {
            family: {"state": status.get("state"), "row_count": status["row_count"]}
            for family, status in data["family_availability"].items()
        }
    elif name.startswith("asset"):
        outcome["names"] = [short(data["resource"]["resource_id"])]
    elif name in {"os", "paas", "software"}:
        outcome["groups"] = {
            group["key"]: group.get("machine_count", group.get("resource_count", group.get("install_count")))
            for group in data["groups"]
        }
        outcome["represented_group_count"] = data["represented_group_count"]
        outcome["scope_qualification"] = data["scope_qualification"]
    elif name in {"os-detail", "paas-detail", "software-detail"}:
        outcome["names"] = _names(
            data.get("machines") or data.get("resources") or data.get("installations") or []
        )
    elif name == "os-lifecycle":
        outcome["key"] = data["normalized_os_key"]
    elif name == "narrative":
        outcome["fact_summary"] = data["fact_summary"]
        outcome["narrative_status"] = data["status"]
    elif name == "export-create":
        manifest = data["export"]
        outcome["export_total"] = manifest["total"]
        outcome["export_scope"] = manifest["scope"]
    elif name == "mappings":
        outcome["mappings"] = sorted(item["raw_name"] for item in data["mappings"])
    return outcome


def call(client: TestClient, route: str, scope_values: Mapping[str, list[str]], principal="admin"):
    method, path, extra, body = ROUTES[route]
    params = [*query(scope_values), *extra.items()]
    response = getattr(client, method)(
        path, params=params, headers=headers(principal), **({"json": body} if body else {})
    )
    return response


def digest(name: str, outcome: dict[str, Any]) -> dict[str, Any]:
    """A compact, readable view of a route outcome for the golden table."""
    if outcome["status"] >= 400:
        return {"status": outcome["status"], "qualification": outcome["details"].get("scope_qualification")}
    keep = ("names", "groups", "key", "export_total", "mappings", "fact_summary", "total")
    result: dict[str, Any] = {"status": outcome["status"], **{k: outcome[k] for k in keep if k in outcome}}
    if "scope_qualification" in outcome:
        result["qualification"] = outcome["scope_qualification"]["status"]
    result["warnings"] = len(outcome["warnings"])
    return result


def route_shapes(readers, port, scope_values, export_root, principal="admin") -> dict[str, dict]:
    """Every route's outcome for one scope, on a fresh client so exports never collide."""
    client = build_client(readers, port, export_root=export_root)
    return {
        route: shape(route, call(client, route, scope_values, principal)) for route in ROUTES
    }
