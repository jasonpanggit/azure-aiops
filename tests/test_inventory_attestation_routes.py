"""Every generation-backed read goes through the one admission that checks the gate attestation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from inventory_scope_routes import PRINCIPALS, ROUTES, headers
from inventory_scope_scenario import OS_KEY, PAAS_KEY, SOFTWARE_KEY, estate, scope_for
from test_copilot_inventory_drilldown_read_port import _drilldown
from test_inventory_product_read_foundation import _attest
from test_inventory_sql_routing import product

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.rbac import Authorizer
from api.telemetry import ApiTelemetry
from intelligence.inventory.exports import InventoryExportStore
from intelligence.inventory.gate_attestation import (
    ATTESTATION_DOCUMENT,
    MIN_ATTESTED_GATE_VERSION,
)
from intelligence.inventory.mapping_service import MappingReadService
from intelligence.inventory.product_authority import InventoryProductAuthority
from intelligence.inventory.product_reader import inventory_product_provider
from intelligence.inventory.query_adapter import InventoryQueryUnavailableError
from intelligence.inventory.sql_routing import SqlRoutedInventoryReadPort
from onboarding.service import SubscriptionOnboardingService
from operations.tools import STATUS_UNAVAILABLE
from storage.onelake_documents import OneLakeDocumentStore as DocumentStore

__all__ = ["estate", "product"]

# Operator-authored mapping decisions live in their own document and read no generation rows.
DOCUMENT_ONLY_ROUTES = {"mappings"}
COMPONENTS = ("get", "/api/v1/service-reliability/components", {}, None)

ATTESTATION_DEFECTS = {
    "missing": None,
    "failed-outcome": {"outcome": "failed"},
    "mismatched-hash": {"product_hash": "0" * 64},
    "mismatched-generation": {"generation": "some-other-generation"},
    "older-gate-version": {"gate_version": MIN_ATTESTED_GATE_VERSION - 1},
    "record-mode-off": {"mode": "off"},
}


def _spoil(estate: Any, defect: str) -> None:
    root = Path(estate.product.root)
    overrides = ATTESTATION_DEFECTS[defect]
    if overrides is None:
        (root / "generations" / estate.product.generation / ATTESTATION_DOCUMENT).unlink()
    else:
        _attest(root, estate.product.manifest, **overrides)


def _client(estate: Any, tmp_path: Path, provider: Any = None) -> TestClient:
    port = SqlRoutedInventoryReadPort(provider or estate.provider, estate.legacy.eol_review)
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(estate.source_root / "onboarding"),
        authenticator=StaticTokenAuthenticator({
            f"scope-characterization-{name}": who for name, who in PRINCIPALS.items()
        }),
        authorizer=Authorizer(), telemetry=ApiTelemetry(),
        inventory_provider=lambda: None,
        inventory_read_port_provider=lambda: port,
        inventory_export_store=InventoryExportStore(DocumentStore(tmp_path / "exports")),
        software_mapping_provider=lambda: MappingReadService(estate.legacy.mapping_repository),
        service_objective_store=_objective_store(tmp_path),
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


def _objective_store(tmp_path: Path) -> Any:
    from operations.service_reliability import ServiceObjectiveStore

    return ServiceObjectiveStore(DocumentStore(tmp_path / "objectives"))


def _call(client: TestClient, route: tuple[str, str, dict[str, Any], Any]) -> Any:
    method, path, params, body = route
    request = getattr(client, method)
    query = {"subscription": "sub-a", **params}
    kwargs: dict[str, Any] = {"params": query, "headers": headers("admin")}
    if body is not None:
        kwargs["json"] = body
    return request(path, **kwargs)


def _all_routes() -> dict[str, tuple[str, str, dict[str, Any], Any]]:
    return {**ROUTES, "components": COMPONENTS}


def test_the_route_table_covers_every_generation_backed_inventory_route() -> None:
    names = set(_all_routes())
    assert {
        "resources", "asset-vm-prod", "os", "os-detail", "os-lifecycle", "paas", "paas-detail",
        "software", "software-detail", "narrative", "export-create", "mappings", "components",
    } <= names


def test_attested_generation_serves_every_route(estate, tmp_path) -> None:
    client = _client(estate, tmp_path)
    outcomes = {name: _call(client, route).status_code for name, route in _all_routes().items()}
    assert {name: code for name, code in outcomes.items() if code == 503} == {}, outcomes


@pytest.mark.parametrize("defect", sorted(ATTESTATION_DEFECTS))
def test_no_http_route_serves_an_unattested_generation(estate, tmp_path, defect) -> None:
    _spoil(estate, defect)
    client = _client(estate, tmp_path)
    estate.sql.calls.clear()
    served = {}
    for name, route in _all_routes().items():
        response = _call(client, route)
        if name in DOCUMENT_ONLY_ROUTES:
            assert not any("inventory_" in call[0] for call in estate.sql.calls)
            continue
        if response.status_code != 503:
            served[name] = response.status_code
    assert served == {}
    # Admission fails before any SQL read of the generation's tables.
    assert not estate.sql.calls


@pytest.mark.parametrize("defect", sorted(ATTESTATION_DEFECTS))
def test_software_is_refused_exactly_like_resources(estate, tmp_path, defect) -> None:
    _spoil(estate, defect)
    client = _client(estate, tmp_path)
    resources = _call(client, ROUTES["resources"])
    software = _call(client, ROUTES["software"])
    assert resources.status_code == software.status_code == 503
    assert resources.json()["error"]["code"] == software.json()["error"]["code"]


@pytest.mark.parametrize("defect", sorted(ATTESTATION_DEFECTS))
def test_every_port_method_refuses_an_unattested_generation(estate, defect) -> None:
    _spoil(estate, defect)
    port = SqlRoutedInventoryReadPort(estate.provider, estate.legacy.eol_review)
    scope = scope_for("sub-a")
    calls = {
        "list_resources": lambda: port.list_resources(scope, limit=5),
        "get_resource": lambda: port.get_resource(scope, "/subscriptions/sub-a/x"),
        "resolve_asset": lambda: port.resolve_asset(scope, "/subscriptions/sub-a/x"),
        "export_rows": lambda: port.export_rows(scope),
        "list_all_resources": lambda: port.list_all_resources(scope),
        "os_collection": lambda: port.os_collection(scope),
        "software_collection": lambda: port.software_collection(scope, offset=0, limit=25),
        "software_group_reader": lambda: port.software_group_reader(),
        "paas_collection": lambda: port.paas_collection(scope),
        "os_detail": lambda: port.os_detail(OS_KEY, scope),
        "software_detail": lambda: port.software_detail("Example App", "1.0", scope),
        "paas_detail": lambda: port.paas_detail(PAAS_KEY, scope),
        "os_lifecycle_group": lambda: port.os_lifecycle_group(OS_KEY, scope),
        "os_lifecycle_review": lambda: port.os_lifecycle_review(OS_KEY, scope),
        "narrative": lambda: port.narrative(scope),
        "list_components": lambda: port.list_components(scope),
        "list_containment": lambda: port.list_containment(scope),
        "evidence_observed_at": lambda: port.evidence_observed_at(scope),
    }
    for name, call in calls.items():
        with pytest.raises(InventoryQueryUnavailableError):
            call()
        assert name  # the failing method is named in the parametrized report


@pytest.mark.parametrize("defect", sorted(ATTESTATION_DEFECTS))
@pytest.mark.parametrize("family", ["os", "software", "paas"])
def test_copilot_drilldown_refuses_an_unattested_generation(estate, defect, family) -> None:
    _spoil(estate, defect)
    port = SqlRoutedInventoryReadPort(estate.provider, estate.legacy.eol_review)
    key = {"os": OS_KEY, "software": SOFTWARE_KEY, "paas": PAAS_KEY}[family]
    result = _drilldown(port, family, key, scope_for("unrestricted"))
    assert result.status == STATUS_UNAVAILABLE


@pytest.mark.parametrize("defect", sorted(ATTESTATION_DEFECTS))
def test_copilot_software_collection_refuses_an_unattested_generation(estate, defect) -> None:
    _spoil(estate, defect)
    port = SqlRoutedInventoryReadPort(estate.provider, estate.legacy.eol_review)
    with pytest.raises(InventoryQueryUnavailableError):
        port.software_collection(scope_for("sub-a"), offset=0, limit=25)


class _PointerCountingAuthority(InventoryProductAuthority):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.pointer_reads = 0
        self.forbid_pointer = False

    def read_pointer(self, *args: Any, **kwargs: Any):
        assert not self.forbid_pointer, "the pointer was resolved a second time"
        self.pointer_reads += 1
        return super().read_pointer(*args, **kwargs)


def _counting_provider(estate: Any) -> Any:
    authority = _PointerCountingAuthority(Path(estate.product.root))
    provider = inventory_product_provider(
        authority, estate.sql, source_root=estate.source_root,
        eol_review=estate.legacy.eol_review, mapping_repository=estate.legacy.mapping_repository,
    )
    provider.authority = authority
    return provider


def test_a_software_read_resolves_the_pointer_once_and_stays_pinned_to_it(estate) -> None:
    provider = _counting_provider(estate)
    port = SqlRoutedInventoryReadPort(provider, estate.legacy.eol_review)
    reader = port.software_group_reader()
    assert provider.authority.pointer_reads == 1
    admitted = estate.product.generation
    # A pointer transition after admission cannot reach the reader: it never looks again.
    provider.authority.forbid_pointer = True
    estate.sql.calls.clear()
    result = reader.collection(scope_for("sub-a"), offset=0, limit=25)
    assert result["product_generation_id"] == admitted
    software_calls = [c for c in estate.sql.calls if "software_observations" in c[0]]
    assert software_calls and all(admitted in c[1] for c in software_calls)


def test_the_collection_and_the_resources_share_one_admission(estate) -> None:
    provider = _counting_provider(estate)
    port = SqlRoutedInventoryReadPort(provider, estate.legacy.eol_review)
    port.list_resources(scope_for("sub-a"), limit=5)
    port.software_collection(scope_for("sub-a"), offset=0, limit=25)
    # The pointer ETag probe is cheap; re-qualification happens per pointer change only,
    # and each call resolved at most one pointer for its single admission.
    assert provider.authority.pointer_reads <= 2
