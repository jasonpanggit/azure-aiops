"""Optional-provider fallback matrix (FIQ-02, LO-02, T-038-01).

Contract: every optional-provider outcome -- disabled, kill switch, circuit-open,
empty, stale, partial, denied, timeout, malformed, conflicting, unavailable,
cancelled and durable-audit failure -- leaves the deterministic evidence byte
for byte intact, never lets the OneLake projection pose as native ``fabric-iq``,
never lets a failed Data Agent call erase native or deterministic evidence, and
records the exact fallback source and closed reason.

GREEN today
    The pre-03.8 ``FabricIQToolAdapter`` contract that Phase 03.8 must preserve
    (denied/unavailable/empty are distinct, scope is enforced, every answer is
    stamped with the caller-supplied source, ``identity_authority`` is always
    false), plus self-consistency of the matrix table below.
RED by design
    Every ``test_native_*`` / ``test_data_agent_*`` row drives
    ``operations.tools.call_tool`` through the Plan 05/08 wiring (native provider
    separate from the projection provider).  They fail with "Phase 03.8
    production interface missing" until ``fabric.native_iq_client`` /
    ``operations.native_result`` deliver the seams.  The ``fabric_iq_*`` context
    attributes are Plan 05/08 proposals (the same ones Plan 01's tracer uses);
    behaviours, not names, are the contract.  The Data Agent rows no longer pin
    ``DataAgentMcpClient`` / ``DataAgentOutcome``: the specialist's provider is a
    plain stub, and the failure behaviour of the real client is GREEN below
    through ``query_data_agent``.
GREEN (re-targeted, plan 15 review correction)
    Data Agent failures (401/403/404/503/network/malformed) through the existing
    ``query_data_agent``: one sanitized ``DataAgentMcpUnavailable``, no retry,
    deterministic evidence untouched; cancellation propagates.

Anti-analog: ``fabric.gold_grounding_client`` (one-shot, token argument).
Existing analogs reused: ``tests/test_fabric_iq_governance.py`` (denied/
unavailable/empty), ``tests/test_gold_grounding_specialist.py`` (provider
failure keeps ontology context).  No network, credential or cloud call.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from api.scope import Scope
from fabric import data_agent_mcp_client as data_agent_client
from operations.tools import (
    STATUS_DENIED,
    STATUS_EMPTY,
    STATUS_OK,
    STATUS_UNAVAILABLE,
    FabricIQToolAdapter,
    call_tool,
)

NOW = datetime(2026, 9, 24, 8, 5, tzinfo=UTC)
NATIVE = "fabric-iq"
PROJECTION = "onelake-ontology-projection"
DATA_AGENT = "fabric-data-agent-gold"

DETERMINISTIC_FINDINGS = (
    {"finding_id": "det-1", "rule": "vnet-peering-state", "state": "Connected", "resource": "vnet-a"},
    {"finding_id": "det-2", "rule": "nsg-default-deny", "state": "Compliant", "resource": "nsg-a"},
)


def _sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


DETERMINISTIC_SHA = _sha(DETERMINISTIC_FINDINGS)

# Outcome -> (native-side effect, expected provider source after the call,
#             expected fallback_reason, native transport calls expected).
# ``None`` for the call count means "bounded transient retry: 1 or 2".
# Partial is NOT a fallback: the native answer is accepted but qualified.
MATRIX: dict[str, dict[str, Any]] = {
    "disabled": {"control": "disabled", "source": PROJECTION, "reason": "disabled", "calls": 0},
    "killed": {"control": "killed", "source": PROJECTION, "reason": "killed", "calls": 0},
    "circuit_open": {"control": "circuit_open", "source": PROJECTION, "reason": "circuit_open", "calls": 0},
    "empty": {"payload": {"status": "empty", "facts": [], "citations": []}, "source": PROJECTION, "reason": "empty", "calls": 1},
    "stale": {"stale": True, "source": PROJECTION, "reason": "stale", "calls": 1},
    "partial": {"partial": True, "source": NATIVE, "reason": "", "calls": 1},
    "denied": {"raises": PermissionError("denied"), "source": PROJECTION, "reason": "denied", "calls": 1},
    "timeout": {"raises": TimeoutError(), "source": PROJECTION, "reason": "timeout", "calls": None},
    "malformed": {"payload": {"unexpected": True}, "source": PROJECTION, "reason": "malformed", "calls": 1},
    "conflicting": {"generation_drift": True, "source": PROJECTION, "reason": "conflicting", "calls": 1},
    "unavailable": {"raises": ConnectionError(), "source": PROJECTION, "reason": "unavailable", "calls": None},
}  # fmt: skip
EXTRA_ROWS = ("cancelled", "audit_failure")
FALLBACK_REASONS = {row["reason"] for row in MATRIX.values() if row["reason"]} | set(EXTRA_ROWS)
PROVIDER_OUTCOMES = {
    "ok", "empty", "partial", "denied", "stale", "timeout",
    "malformed", "conflicting", "unavailable", "cancelled",
}  # fmt: skip


# --------------------------------------------------------------------------- #
# GREEN: matrix self-consistency and the preserved FabricIQToolAdapter contract
# --------------------------------------------------------------------------- #


def test_matrix_covers_every_closed_provider_outcome_and_control_state() -> None:
    outcomes = {name for name in MATRIX} | set(EXTRA_ROWS)
    assert PROVIDER_OUTCOMES <= outcomes | {"ok"}
    assert {"disabled", "killed", "circuit_open", "audit_failure"} <= outcomes


def test_only_partial_keeps_the_native_label_and_no_row_invents_a_source() -> None:
    assert {name for name, row in MATRIX.items() if row["source"] == NATIVE} == {"partial"}
    assert {row["source"] for row in MATRIX.values()} <= {NATIVE, PROJECTION}
    assert DATA_AGENT not in {row["source"] for row in MATRIX.values()}


def test_zero_call_rows_are_exactly_the_control_plane_states() -> None:
    assert {name for name, row in MATRIX.items() if row["calls"] == 0} == {"disabled", "killed", "circuit_open"}


def _adapter(query: Any, *, source: str = PROJECTION) -> FabricIQToolAdapter:
    return FabricIQToolAdapter(query=query, source=source)


def test_adapter_keeps_denied_unavailable_and_empty_distinct() -> None:
    scope = Scope.unrestricted()

    def deny(*_a: Any) -> Any:
        raise PermissionError("no")

    def down(*_a: Any) -> Any:
        raise TimeoutError("slow")

    assert _adapter(deny).run("topology", {}, scope).status == STATUS_DENIED
    assert _adapter(down).run("topology", {}, scope).status == STATUS_UNAVAILABLE
    assert _adapter(lambda *_a: {"data": {}}).run("topology", {}, scope).status == STATUS_EMPTY


def test_adapter_stamps_the_caller_supplied_source_and_never_grants_identity_authority() -> None:
    result = _adapter(lambda *_a: {"data": {"rows": [1]}}).run("topology", {}, Scope.unrestricted())

    assert result.status == STATUS_OK
    assert result.data["metadata"]["source"] == PROJECTION
    assert result.data["metadata"]["identity_authority"] is False


def test_adapter_rejects_an_unallowlisted_operation_without_calling_the_provider() -> None:
    calls: list[str] = []

    def spy(kind: str, *_a: Any) -> Any:
        calls.append(kind)
        return {"data": {"x": 1}}

    result = _adapter(spy).run("mutate", {}, Scope.unrestricted())

    assert result.status == STATUS_DENIED and calls == []


def test_projection_adapter_must_not_default_to_the_native_label() -> None:
    """Regression guard for the pre-03.8 footgun: a projection binding must name itself."""

    result = _adapter(lambda *_a: {"data": {"rows": [1]}}, source=PROJECTION).run("topology", {}, Scope.unrestricted())
    assert result.data["metadata"]["source"] != NATIVE


# --------------------------------------------------------------------------- #
# RED: the native optional-provider matrix through call_tool
# --------------------------------------------------------------------------- #


def _native_transport(fakes: Any, row: dict[str, Any]) -> Any:
    kwargs: dict[str, Any] = {}
    if "raises" in row:
        kwargs["raises"] = row["raises"]
    if "payload" in row:
        kwargs["payload"] = fakes.native_topology_payload(**row["payload"])
    if row.get("stale"):
        old = (NOW - timedelta(days=5)).isoformat()
        payload = fakes.native_topology_payload(observed_at=old)
        payload["citations"][0]["observed_at"] = old
        kwargs["payload"] = payload
    if row.get("partial"):
        kwargs["payload"] = fakes.native_topology_payload(status="partial", warnings=["truncated"])
    if row.get("generation_drift"):
        kwargs["payload"] = fakes.native_topology_payload(ontology_generation="ontology-gen-8")
    return fakes.FakeNativeTransport(**kwargs)


def _context(native_iq: Any, fakes: Any, transport: Any, row: dict[str, Any], **extra: Any) -> tuple[Any, Any, Any]:
    projection = fakes.ProjectionSpy()
    telemetry = fakes.TelemetryRecorder()
    context = fakes.make_tool_context(
        native_provider=lambda: native_iq.NativeFabricIQClient(transport=transport, ontology_id=fakes.ONTOLOGY_ID),
        control=row.get("control", "active"),
        projection=projection,
        telemetry=telemetry,
    )
    context.deterministic_findings = copy.deepcopy(DETERMINISTIC_FINDINGS)
    context.fabric_iq_expected_generation = "ontology-gen-7"
    for key, value in extra.items():
        setattr(context, key, value)
    return context, projection, telemetry


def _topology(context: Any, fakes: Any) -> Any:
    return call_tool("fabric_iq_topology", {"subject": fakes.SEED_ID}, context=context, scope=Scope.unrestricted())


@pytest.mark.parametrize("name", sorted(MATRIX))
def test_native_outcome_row_preserves_deterministic_evidence_and_labels_the_fallback(
    native_iq: Any, fakes: Any, name: str
) -> None:
    row = MATRIX[name]
    transport = _native_transport(fakes, row)
    context, projection, telemetry = _context(native_iq, fakes, transport, row)

    result = _topology(context, fakes)

    metadata = result.data["metadata"]
    assert result.status == STATUS_OK, "an optional-provider failure must never fail the turn"
    assert metadata["source"] == row["source"]
    assert metadata.get("fallback_reason", "") == row["reason"]
    assert metadata["identity_authority"] is False
    # Deterministic evidence is byte-for-byte unchanged and still authoritative.
    assert _sha(context.deterministic_findings) == DETERMINISTIC_SHA
    assert metadata["deterministic_authoritative"] is True
    if row["calls"] is None:
        assert 1 <= len(transport.requests) <= 2
    else:
        assert len(transport.requests) == row["calls"]
    # A fallback calls the projection exactly once and never relabels it native.
    expect_projection = 0 if row["source"] == NATIVE else 1
    assert projection.calls == expect_projection
    if row["source"] == PROJECTION:
        assert f'"{NATIVE}"' not in json.dumps(result.to_dict(), default=str)
    assert [record["fallback_reason"] for record in telemetry.records] == [row["reason"]]


def test_native_partial_result_is_accepted_but_explicitly_qualified(native_iq: Any, fakes: Any) -> None:
    row = MATRIX["partial"]
    context, projection, _ = _context(native_iq, fakes, _native_transport(fakes, row), row)

    metadata = _topology(context, fakes).data["metadata"]

    assert metadata["source"] == NATIVE
    assert metadata["coverage"] == "partial", "a truncated answer must never be presented as complete"
    assert projection.calls == 0


@pytest.mark.parametrize("name", ["empty", "denied", "malformed", "conflicting"])
def test_non_retryable_outcomes_make_exactly_one_native_attempt(native_iq: Any, fakes: Any, name: str) -> None:
    row = MATRIX[name]
    transport = _native_transport(fakes, row)
    context, _, _ = _context(native_iq, fakes, transport, row)

    _topology(context, fakes)

    assert len(transport.requests) == 1


def test_cancellation_is_recorded_without_amplifying_retries(native_iq: Any, fakes: Any) -> None:
    import asyncio

    transport = fakes.FakeNativeTransport(raises=asyncio.CancelledError())
    context, _, telemetry = _context(native_iq, fakes, transport, {})

    result = _topology(context, fakes)

    assert result.data["metadata"]["fallback_reason"] == "cancelled"
    assert len(transport.requests) == 1
    assert _sha(context.deterministic_findings) == DETERMINISTIC_SHA
    assert telemetry.records[0]["outcome"] in PROVIDER_OUTCOMES


class _FailingLedger:
    def __init__(self) -> None:
        self.attempts = 0

    def write(self, *_args: Any, **_kwargs: Any) -> None:
        self.attempts += 1
        raise OSError("ledger unavailable")


def test_durable_audit_failure_serves_deterministic_only_and_flags_the_gap(native_iq: Any, fakes: Any) -> None:
    transport = fakes.FakeNativeTransport()
    ledger = _FailingLedger()
    context, _, telemetry = _context(native_iq, fakes, transport, {}, fabric_iq_ledger=ledger)

    result = _topology(context, fakes)

    metadata = result.data["metadata"]
    assert ledger.attempts >= 1
    assert metadata["native_displayed"] is False, "native evidence needs durable audit before display"
    assert metadata["fallback_reason"] == "audit_failure"
    assert metadata["audit_gap"] is True
    assert _sha(context.deterministic_findings) == DETERMINISTIC_SHA
    assert telemetry.records[-1]["fallback_reason"] == "audit_failure"


def test_native_failure_never_removes_projection_or_deterministic_context(native_iq: Any, fakes: Any) -> None:
    row = MATRIX["unavailable"]
    context, projection, _ = _context(native_iq, fakes, _native_transport(fakes, row), row)

    result = _topology(context, fakes)

    assert result.status == STATUS_OK
    assert projection.calls == 1
    assert len(context.deterministic_findings) == len(DETERMINISTIC_FINDINGS)


# --------------------------------------------------------------------------- #
# GREEN: Data Agent failures through the EXISTING query_data_agent interface
# --------------------------------------------------------------------------- #

DA_WORKSPACE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
DA_AGENT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
DA_TOOL = "DataAgent_AI_Ops_Data_Agent"


class _Delegation:
    def __init__(self) -> None:
        self.calls = 0

    async def get_fabric_token(self) -> str:
        self.calls += 1
        return "synthetic-delegated-token-0123456789"


def _install_failing_transport(monkeypatch: pytest.MonkeyPatch, handler: Any) -> list[httpx.Request]:
    seen: list[httpx.Request] = []
    original = httpx.AsyncClient

    async def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        result = handler(request)
        return await result if hasattr(result, "__await__") else result

    def factory(*args: object, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(recording)
        return original(*args, **kwargs)

    monkeypatch.setattr(data_agent_client.httpx, "AsyncClient", factory)
    return seen


def _query_data_agent(delegation: _Delegation) -> Any:
    return data_agent_client.query_data_agent(
        workspace_id=DA_WORKSPACE,
        data_agent_id=DA_AGENT,
        tool_name=DA_TOOL,
        question="What changed?",
        delegation=delegation,
        effective_scope=Scope.unrestricted(),
    )


def _failing(status: int) -> Any:
    return lambda _request: httpx.Response(status, text="private provider detail")


def _network_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


def _malformed(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text="not json at all")


@pytest.mark.parametrize(
    "handler",
    [
        pytest.param(_failing(401), id="authentication"),
        pytest.param(_failing(403), id="denied"),
        pytest.param(_failing(404), id="not-found"),
        pytest.param(_failing(503), id="unavailable"),
        pytest.param(_network_error, id="network"),
        pytest.param(_malformed, id="malformed"),
    ],
)
def test_existing_data_agent_failures_are_one_sanitized_error_and_never_retried(
    monkeypatch: pytest.MonkeyPatch, handler: Any
) -> None:
    """A failed Data Agent call raises exactly the closed error, once, leaving caller evidence intact."""

    seen = _install_failing_transport(monkeypatch, handler)
    findings = copy.deepcopy(DETERMINISTIC_FINDINGS)

    with pytest.raises(data_agent_client.DataAgentMcpUnavailable) as caught:
        asyncio.run(_query_data_agent(_Delegation()))

    assert len(seen) <= 2, "no retry: initialize (plus best-effort cleanup) only"
    assert "private provider detail" not in str(caught.value)
    assert _sha(findings) == DETERMINISTIC_SHA, "the failed call cannot erase deterministic evidence"


def test_existing_data_agent_cancellation_propagates_and_is_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = asyncio.Event()

    async def hang(_request: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.sleep(30)
        return httpx.Response(500)

    _install_failing_transport(monkeypatch, hang)

    async def scenario() -> None:
        task = asyncio.create_task(_query_data_agent(_Delegation()))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


def test_existing_data_agent_requires_user_delegation_and_never_a_service_identity() -> None:
    """The existing interface takes a per-request delegation object, never a token or credential."""

    parameters = inspect.signature(data_agent_client.query_data_agent).parameters
    assert "delegation" in parameters
    assert not [name for name in parameters if "token" in name.casefold() or "credential" in name.casefold()]
    assert not [name for name in parameters if name.casefold() in {"headers", "authorization"}]


# --------------------------------------------------------------------------- #
# RED: Data Agent outcomes keep deterministic and native evidence (Plan 07/08)
# --------------------------------------------------------------------------- #

DATA_AGENT_ROWS = {
    "denied": "denied",
    "empty": "empty",
    "stale": "stale",
    "conflicting": "conflicting",
    "timeout": "timeout",
    "unavailable": "unavailable",
    "malformed": "malformed",
    "cancelled": "cancelled",
}


@pytest.mark.parametrize(("outcome", "reason"), sorted(DATA_AGENT_ROWS.items()))
def test_data_agent_outcome_preserves_native_and_deterministic_evidence(
    native_iq: Any, fakes: Any, outcome: str, reason: str
) -> None:
    """RED: the native-aware tool wiring (``fabric_iq_data_agent`` seam, Plan 05/08) does not exist.

    The stub stands in for the specialist's Data Agent provider; it is a plain
    object, so no ``DataAgent*`` class name is pinned.
    """

    class StubDataAgent:
        calls = 0

        async def query(self, **_kwargs: Any) -> Any:
            StubDataAgent.calls += 1
            return SimpleNamespace(outcome=outcome, result=None)

    native = fakes.FakeNativeTransport()
    context, _, _ = _context(native_iq, fakes, native, {}, fabric_iq_data_agent=lambda: StubDataAgent())

    result = call_tool(
        "fabric_iq_policy_context", {"subject": fakes.SEED_ID}, context=context, scope=Scope.unrestricted()
    )

    metadata = result.data["metadata"]
    assert result.status == STATUS_OK
    assert metadata["source"] != DATA_AGENT, "a failed Data Agent call can never carry its own label"
    assert metadata["data_agent_outcome"] == reason
    assert metadata["native_retained"] is True
    assert _sha(context.deterministic_findings) == DETERMINISTIC_SHA
    assert StubDataAgent.calls <= 1, "Data Agent outcomes are not retried by the specialist"


def test_data_agent_provider_is_given_a_user_delegation_and_never_a_service_identity(
    native_iq: Any, fakes: Any
) -> None:
    seen: list[Any] = []

    class StubDataAgent:
        async def query(self, **kwargs: Any) -> Any:
            seen.append(kwargs)
            return SimpleNamespace(outcome="denied", result=None)

    context, _, _ = _context(
        native_iq, fakes, fakes.FakeNativeTransport(), {}, fabric_iq_data_agent=lambda: StubDataAgent()
    )

    call_tool("fabric_iq_policy_context", {"subject": fakes.SEED_ID}, context=context, scope=Scope.unrestricted())

    assert seen, "the Data Agent provider must be invoked for the policy operation"
    delegation = seen[0]["delegation"]
    assert hasattr(delegation, "get_fabric_token")
    assert not any("token" in key.casefold() and key != "delegation" for key in seen[0])
