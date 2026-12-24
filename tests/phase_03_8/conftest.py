"""Bounded fakes for the Phase 03.8 native Fabric IQ topology tracer.

The production interfaces (``fabric.native_iq_client`` and
``operations.native_result``) do not exist yet.  They are therefore resolved
lazily inside fixtures: the test modules always *collect*, and each test is a
deliberate RED that is reported as an EXPECTED failure (``pytest.xfail`` with a
precise "production interface missing" reason) until Plans 05-06 deliver the
interface.  Because the helper only xfails while the interface is absent, the
very same test then runs for real, and an assertion failure turns the suite red,
with no marker to remove.

Nothing here touches the network, a credential, or a cloud endpoint.  The
fake transport stands in for the first-party ``fabric_iq_preview`` surface and
keeps its own receipt list so a test can observe native work independently of
the client under test.

Test modules obtain these helpers through the ``fakes`` fixture; importing a
``conftest`` module by name is ambiguous with ``tests/conftest.py``.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

SEED_ID = (
    "/subscriptions/sub-a/resourceGroups/rg-a/providers/"
    "Microsoft.Network/virtualNetworks/vnet-a"
)
PEER_ID = (
    "/subscriptions/sub-a/resourceGroups/rg-a/providers/"
    "Microsoft.Network/virtualNetworks/vnet-b"
)
OUT_OF_SCOPE_ID = (
    "/subscriptions/sub-b/resourceGroups/rg-b/providers/"
    "Microsoft.Network/virtualNetworks/vnet-z"
)
ONTOLOGY_ID = "ontology-aiops"
SCOPE_FINGERPRINT = "scope-fp-0123456789abcdef"
OBSERVED_AT = datetime(2026, 9, 24, 8, 0, tzinfo=UTC)

NATIVE_SOURCE = "fabric-iq"
PROJECTION_SOURCE = "onelake-ontology-projection"
NATIVE_SURFACE = "fabric_iq_preview"
PROJECTION_SURFACE = "in-process-onelake-projection"

# Closed vocabulary shared with PATTERNS "Error and outcome handling".
PROVIDER_OUTCOMES = (
    "ok",
    "empty",
    "partial",
    "denied",
    "stale",
    "timeout",
    "malformed",
    "conflicting",
    "unavailable",
    "cancelled",
)


def require_interface(module_name: str, *names: str) -> ModuleType:
    """Import a production module and require that it exports ``names``.

    A missing module/symbol is the intended RED state: the test is reported as an
    expected failure (``pytest.xfail``) whose reason names exactly what Phase 03.8
    must still deliver.  Once the interface exists this helper returns the module
    and the test body runs normally.  An unrelated ``ModuleNotFoundError`` (a typo
    or a missing third-party dependency) is re-raised, never masked as xfail.
    """

    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name is not None and module_name.startswith(exc.name):
            pytest.xfail(f"Phase 03.8 production interface missing: module {module_name!r}")
        raise
    missing = [name for name in names if not hasattr(module, name)]
    if missing:
        pytest.xfail(f"Phase 03.8 production interface missing: {module_name}.{missing}")
    return module


@pytest.fixture
def native_iq() -> ModuleType:
    return require_interface(
        "fabric.native_iq_client",
        "NativeFabricIQClient",
        "NativeFabricIQPort",
        "NativeFabricIQRequest",
        "NativeFabricIQTransportReceipt",
    )


@pytest.fixture
def native_result() -> ModuleType:
    return require_interface(
        "operations.native_result",
        "NativeResult",
        "NativeEntity",
        "NativeRelationship",
        "NativePath",
        "NativeCitation",
        "ProviderOutcome",
        "admit_native_result",
    )


def native_topology_payload(**overrides: Any) -> dict[str, Any]:
    """A provider envelope shaped like ``fabric-native-result.v1`` (AI-SPEC 4b.1).

    Field names beyond the AI-SPEC envelope are NOT guessed: the live payload
    shape is unverified until the Plan 04 sanitized live probe, so only the
    documented strict envelope is modelled.
    """

    payload: dict[str, Any] = {
        "schema_version": "fabric-native-result.v1",
        "source": NATIVE_SOURCE,
        "operation": "topology",
        "status": "ok",
        "query_surface": NATIVE_SURFACE,
        "ontology_id": ONTOLOGY_ID,
        "ontology_generation": "ontology-gen-7",
        "product_generation": "product-gen-3",
        "authorization_mode": "delegated-exchange",
        "scope_fingerprint": SCOPE_FINGERPRINT,
        "scope_checked": True,
        "identity_authority": False,
        "observed_at": OBSERVED_AT.isoformat(),
        "facts": [
            {
                "fact_id": "fact-1",
                "subject_id": SEED_ID,
                "predicate": "peeredWith",
                "object_id": PEER_ID,
                "summary": "vnet-a is peered with vnet-b.",
                "citation_ids": ["cite-1"],
            }
        ],
        "citations": [
            {
                "citation_id": "cite-1",
                "source_ref": "ontology://relationship/rel-1",
                "entity_id": SEED_ID,
                "relationship_id": "rel-1",
                "observed_at": OBSERVED_AT.isoformat(),
                "confidence": 0.9,
            }
        ],
        "warnings": [],
    }
    payload.update(overrides)
    return payload


def projection_topology_payload() -> dict[str, Any]:
    """The existing in-process OneLake projection answer (never native)."""

    return native_topology_payload(
        source=PROJECTION_SOURCE,
        query_surface=PROJECTION_SURFACE,
        ontology_id="",
        authorization_mode="managed-identity",
    )


class FakeInventory:
    """InventoryReadPort stand-in: the sole resource identity authority."""

    def __init__(self, known: tuple[str, ...] = (SEED_ID, PEER_ID)) -> None:
        self._known = {item.casefold(): item for item in known}
        self.calls: list[str] = []

    def get_resource(self, scope: Any, resource_id: str) -> Mapping[str, Any] | None:
        self.calls.append(resource_id)
        canonical = self._known.get(resource_id.casefold())
        return {"resource_id": canonical} if canonical else None


@dataclass(frozen=True)
class FakeTransportReceipt:
    """What the fake native service itself observed (independent of the client)."""

    receipt_id: str
    surface: str
    operation: str
    call_index: int


@dataclass
class FakeNativeTransport:
    """Fake ``fabric_iq_preview`` transport with an independent receipt log."""

    payload: Mapping[str, Any] = field(default_factory=native_topology_payload)
    raises: BaseException | None = None
    requests: list[Any] = field(default_factory=list)
    receipts: list[FakeTransportReceipt] = field(default_factory=list)

    async def send(self, request: Any) -> tuple[Mapping[str, Any], str]:
        self.requests.append(request)
        if self.raises is not None:
            raise self.raises
        receipt = FakeTransportReceipt(
            receipt_id=f"fake-native-receipt-{len(self.receipts) + 1}",
            surface=NATIVE_SURFACE,
            operation=str(getattr(request, "operation", "")),
            call_index=len(self.receipts) + 1,
        )
        self.receipts.append(receipt)
        return dict(self.payload), receipt.receipt_id


class ProjectionSpy:
    """Counts calls into the local OneLake projection callback."""

    def __init__(self, payload: Mapping[str, Any] | None = None) -> None:
        self.calls = 0
        self._payload = dict(payload or projection_topology_payload())

    def __call__(self, *_args: Any, **_kwargs: Any) -> Mapping[str, Any]:
        self.calls += 1
        return dict(self._payload)


class TelemetryRecorder:
    """Records only bounded telemetry dimensions."""

    def __init__(self) -> None:
        self.records: list[dict[str, str]] = []

    def record(
        self, *, source: str, operation: str, outcome: str, fallback_reason: str = ""
    ) -> None:
        self.records.append(
            {
                "source": source,
                "operation": operation,
                "outcome": outcome,
                "fallback_reason": fallback_reason,
            }
        )


def make_tool_context(
    *,
    native_provider: Callable[[], Any] | None,
    control: str = "active",
    projection: ProjectionSpy | None = None,
    telemetry: TelemetryRecorder | None = None,
    inventory: FakeInventory | None = None,
) -> SimpleNamespace:
    """Context object for ``operations.tools.call_tool``.

    ``fabric_iq_native_provider`` / ``fabric_iq_native_control`` /
    ``fabric_iq_telemetry`` are the *new* seams Plan 05 must add next to the
    existing ``fabric_iq_provider`` (the projection adapter); the tracer pins
    that the two providers are separate.
    """

    return SimpleNamespace(
        fabric_iq_native_provider=lambda: native_provider() if native_provider else None,
        fabric_iq_native_control=lambda: control,
        fabric_iq_projection=projection or ProjectionSpy(),
        fabric_iq_telemetry=telemetry or TelemetryRecorder(),
        inventory_read_port=inventory or FakeInventory(),
    )


@pytest.fixture
def fakes() -> SimpleNamespace:
    """Expose this module's helpers to test modules without importing conftest."""

    return SimpleNamespace(
        **{
            name: value
            for name, value in globals().items()
            if not name.startswith("_") and name not in {"fakes"}
        }
    )
