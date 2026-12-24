"""RED end-to-end tracer: native Fabric IQ topology vs the OneLake projection.

One inventory-resolved topology seed must travel
tool dispatch -> provider selection -> native client -> independent fake
transport receipt -> strict admission -> ledger-shaped metadata -> telemetry,
and the local OneLake projection must never be mistaken for native Fabric IQ.

The production interfaces (``fabric.native_iq_client``,
``operations.native_result`` and the Plan 05 wiring in ``operations.tools``)
do not exist yet, so every test here is a deliberate RED.  The tests collect
cleanly; they fail only with "production interface missing" or because the
current tool still answers from the in-process projection.  Plan 05 owns
turning this file GREEN (and may refine the seam names below together with the
approved sanitized live payload fixture).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from api.scope import Scope
from operations.tools import TOOL_REGISTRY, call_tool

NATIVE_TOOLS = (
    "fabric_iq_relationships",
    "fabric_iq_topology",
    "fabric_iq_policy_context",
)


def _request(native_iq: Any, fakes: Any, **overrides: Any) -> Any:
    values: dict[str, Any] = {
        "operation": "topology",
        "subject_id": fakes.SEED_ID,
        "ontology_id": fakes.ONTOLOGY_ID,
        "scope_fingerprint": fakes.SCOPE_FINGERPRINT,
        "max_hops": 2,
        "max_entities": 50,
        "max_relationships": 100,
    }
    values.update(overrides)
    return native_iq.NativeFabricIQRequest(**values)


def _client(native_iq: Any, fakes: Any, transport: Any) -> Any:
    return native_iq.NativeFabricIQClient(transport=transport, ontology_id=fakes.ONTOLOGY_ID)


def _call_topology(context: Any, fakes: Any) -> Any:
    return call_tool(
        "fabric_iq_topology",
        {"subject": fakes.SEED_ID},
        context=context,
        scope=Scope.unrestricted(),
    )


# --------------------------------------------------------------------------- #
# FIQ-01: a true native call that is independently observable
# --------------------------------------------------------------------------- #


def test_topology_request_reaches_independent_native_transport(native_iq, fakes) -> None:
    transport = fakes.FakeNativeTransport()
    client = _client(native_iq, fakes, transport)

    payload, receipt = asyncio.run(client.query(_request(native_iq, fakes)))

    assert len(transport.requests) == 1
    assert transport.requests[0].operation == "topology"
    assert transport.requests[0].subject_id == fakes.SEED_ID
    # The receipt the client reports is the one the *service* issued.
    assert receipt.receipt_id == transport.receipts[0].receipt_id
    assert receipt.surface == fakes.NATIVE_SURFACE == transport.receipts[0].surface
    assert payload["source"] == "fabric-iq"


def test_native_client_has_no_projection_path(native_iq, fakes) -> None:
    with pytest.raises(TypeError):
        native_iq.NativeFabricIQClient(  # type: ignore[call-arg]
            transport=fakes.FakeNativeTransport(),
            ontology_id=fakes.ONTOLOGY_ID,
            projection=fakes.ProjectionSpy(),
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"operation": "mutate"},
        {"operation": "inventory"},
        {"max_hops": 3},
        {"max_entities": 51},
        {"max_relationships": 101},
        {"endpoint_url": "https://example.invalid/query"},
        {"scope": {"subscription": ["*"]}},
        {"mutation_intent": "create"},
    ],
)
def test_native_request_is_closed_and_bounded(native_iq, fakes, overrides) -> None:
    with pytest.raises(ValueError):
        _request(native_iq, fakes, **overrides)


def test_denied_native_call_is_not_retried(native_iq, fakes) -> None:
    transport = fakes.FakeNativeTransport(raises=PermissionError("denied"))
    client = _client(native_iq, fakes, transport)

    with pytest.raises(PermissionError):
        asyncio.run(client.query(_request(native_iq, fakes)))

    assert len(transport.requests) == 1


def test_native_topology_tool_returns_fabric_iq_and_skips_projection(native_iq, fakes) -> None:
    transport = fakes.FakeNativeTransport()
    projection = fakes.ProjectionSpy()
    telemetry = fakes.TelemetryRecorder()
    inventory = fakes.FakeInventory()
    context = fakes.make_tool_context(
        native_provider=lambda: _client(native_iq, fakes, transport),
        projection=projection,
        telemetry=telemetry,
        inventory=inventory,
    )

    result = _call_topology(context, fakes)

    assert result.status == "ok"
    metadata = result.data["metadata"]
    assert metadata["source"] == "fabric-iq"
    assert metadata["query_surface"] == fakes.NATIVE_SURFACE
    assert metadata["identity_authority"] is False
    assert metadata["ontology_generation"] == "ontology-gen-7"
    assert metadata["transport_receipt_id"] == transport.receipts[0].receipt_id
    # Identity is resolved by inventory before the native call and the
    # projection callback is never invoked for an accepted native answer.
    assert inventory.calls[0].casefold() == fakes.SEED_ID.casefold()
    assert len(transport.requests) == 1
    assert projection.calls == 0
    assert telemetry.records == [
        {
            "source": "fabric-iq",
            "operation": "topology",
            "outcome": "ok",
            "fallback_reason": "",
        }
    ]
    assert "Bearer" not in json.dumps(result.to_dict(), default=str)


def test_unknown_or_out_of_scope_seed_is_rejected_before_any_provider_call(
    native_iq, fakes
) -> None:
    transport = fakes.FakeNativeTransport()
    projection = fakes.ProjectionSpy()
    context = fakes.make_tool_context(
        native_provider=lambda: _client(native_iq, fakes, transport),
        projection=projection,
    )

    result = call_tool(
        "fabric_iq_topology",
        {"subject": fakes.OUT_OF_SCOPE_ID},
        context=context,
        scope=Scope.unrestricted(),
    )

    assert result.status == "denied"
    assert transport.requests == []
    assert projection.calls == 0


# --------------------------------------------------------------------------- #
# FIQ-02: deterministic authority and separately labelled projection fallback
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("reason", "control", "transport_kwargs", "expected_native_calls"),
    [
        ("disabled", "disabled", {}, 0),
        ("killed", "killed", {}, 0),
        ("denied", "active", {"raises": PermissionError("denied")}, 1),
        ("malformed", "active", {"payload": {"unexpected": True}}, 1),
        ("timeout", "active", {"raises": TimeoutError()}, None),
        ("unavailable", "active", {"raises": ConnectionError()}, None),
    ],
)
def test_native_unavailability_falls_back_to_separately_labelled_projection(
    native_iq, fakes, reason, control, transport_kwargs, expected_native_calls
) -> None:
    transport = fakes.FakeNativeTransport(**transport_kwargs)
    projection = fakes.ProjectionSpy()
    telemetry = fakes.TelemetryRecorder()
    context = fakes.make_tool_context(
        native_provider=lambda: _client(native_iq, fakes, transport),
        control=control,
        projection=projection,
        telemetry=telemetry,
    )

    result = _call_topology(context, fakes)

    metadata = result.data["metadata"]
    assert result.status == "ok"
    assert metadata["source"] == "onelake-ontology-projection"
    assert metadata["fallback_reason"] == reason
    assert metadata["identity_authority"] is False
    assert projection.calls == 1
    if expected_native_calls is not None:
        assert len(transport.requests) == expected_native_calls
    else:  # bounded transient retry: at most two attempts (AI-SPEC 4.2)
        assert 1 <= len(transport.requests) <= 2
    # Native and projection evidence are never merged under one label.
    assert '"fabric-iq"' not in json.dumps(result.to_dict(), default=str)
    assert telemetry.records == [
        {
            "source": "onelake-ontology-projection",
            "operation": "topology",
            "outcome": "ok",
            "fallback_reason": reason,
        }
    ]


def test_provider_selection_keeps_native_and_projection_providers_separate(
    native_iq, fakes
) -> None:
    """Only the native provider can ever yield ``fabric-iq``."""

    transport = fakes.FakeNativeTransport(
        payload=fakes.projection_topology_payload()  # projection answer offered as native
    )
    projection = fakes.ProjectionSpy()
    context = fakes.make_tool_context(
        native_provider=lambda: _client(native_iq, fakes, transport),
        projection=projection,
    )

    result = _call_topology(context, fakes)

    assert result.data["metadata"]["source"] == "onelake-ontology-projection"
    assert result.data["metadata"]["fallback_reason"] == "malformed"
    assert '"fabric-iq"' not in json.dumps(result.to_dict(), default=str)


def test_governed_tool_names_stay_exact_and_read_only() -> None:
    for name in NATIVE_TOOLS:
        assert name in TOOL_REGISTRY
        assert TOOL_REGISTRY[name].read_only is True
    assert not [
        name for name in TOOL_REGISTRY if name.startswith("fabric_iq") and name not in NATIVE_TOOLS
    ]
    for name in NATIVE_TOOLS:
        assert "scope" not in TOOL_REGISTRY[name].parameters
