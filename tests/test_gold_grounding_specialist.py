from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from api.scope import SCOPE_DIMENSIONS, Scope
from fabric import data_agent_mcp_client as mcp
from fabric.gold_grounding_client import GoldGroundingUnavailable
from fabric_pipelines.gold_grounding_contract import GoldGroundedFinding
from operations import gold_grounding_specialist
from operations.foundry_agent import (
    MAX_CONTEXT_CHARS,
    AgentAnswer,
    FoundryAgentError,
    MicrosoftAgentFrameworkFoundryAgent,
    _serialize_bounded_context,
)
from operations.gold_grounding_specialist import (
    GoldGroundingScope,
    gold_grounding_configured,
)
from operations.gold_grounding_specialist import (
    answer_with_gold_grounding as _answer_with_gold_grounding,
)

_RESOURCE_ID = "/subscriptions/sub-1/resourceGroups/rg-1/providers/Microsoft.Compute/virtualMachines/vm-a"
_WORKSPACE_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_AGENT_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_OTHER_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
_TOOL_NAME = "DataAgent_AI_Ops_Data_Agent"


@dataclass(frozen=True)
class _Scope:
    fabric_workspace_id: str = _WORKSPACE_ID
    gold_grounding_agent_id: str = _AGENT_ID
    gold_grounding_tool_name: str = _TOOL_NAME
    evidence_refs: frozenset[str] = frozenset({"ontology"})
    resource_ids: frozenset[str] = frozenset({_RESOURCE_ID})


class _Delegation:
    def __init__(self, value: str = "synthetic.delegated-user-token") -> None:
        self.calls = 0
        self.value = value

    async def get_fabric_token(self) -> str:
        self.calls += 1
        return self.value


async def answer_with_gold_grounding(**kwargs):
    kwargs.setdefault("delegation", _Delegation())
    kwargs.setdefault("provider_context", _default_provider_context())
    return await _answer_with_gold_grounding(**kwargs)


def _patch_gold_query(monkeypatch, fake) -> None:
    async def query(**kwargs):
        result = fake(**kwargs)
        return await result if inspect.isawaitable(result) else result

    monkeypatch.setattr("operations.gold_grounding_specialist.query_gold_grounding", query)


def _install_mcp_server(monkeypatch, tool_response, *, on_call=None):
    calls = []

    async def handler(request):
        payload = json.loads(await request.aread()) if request.method == "POST" else None
        method = payload["method"] if payload else request.method
        calls.append(method)
        if method == "initialize":
            result = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "Fabric", "version": "1"},
            }
            return httpx.Response(
                200,
                headers={"Mcp-Session-Id": "session-1"},
                json={"jsonrpc": "2.0", "id": payload["id"], "result": result},
            )
        if method in {"notifications/initialized", "notifications/cancelled"}:
            return httpx.Response(202)
        if method == "tools/list":
            result = {
                "tools": [{
                    "name": _TOOL_NAME,
                    "inputSchema": {
                        "type": "object",
                        "properties": {"prompt_text": {"type": "string"}},
                        "required": ["prompt_text"],
                    },
                }]
            }
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result})
        if method == "server/discover":
            result = {"capabilities": {"extensions": {}}}
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result})
        if method == "tools/call":
            if on_call is not None:
                return await on_call(request, payload)
            return httpx.Response(200, json=tool_response)
        if method == "DELETE":
            return httpx.Response(204)
        raise AssertionError(f"Unexpected method {method}")

    original = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return original(*args, **kwargs)

    monkeypatch.setattr(mcp.httpx, "AsyncClient", factory)
    return calls


@pytest.fixture(autouse=True)
def _clear_setup_bindings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "FABRIC_WORKSPACE_ID",
        "FABRIC_GOLD_GROUNDING_AGENT_ID",
        "FABRIC_GOLD_GROUNDING_TOOL_NAME",
        "FABRIC_DELEGATED_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)


class _Agent:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def answer_findings(self, **kwargs):
        self.calls.append(kwargs)
        return AgentAnswer(text="ok", agent_name="operations-copilot")


@pytest.mark.parametrize("mode", ["mediated", "executive"])
def test_async_maf_grounding_rejects_tool_free_modes_before_provider_io(
    monkeypatch, mode
):
    for name in (
        "AIOPS_AZURE_MCP_URL",
        "AIOPS_AZURE_MCP_AUDIENCE",
        "AIOPS_AZURE_MCP_API_CLIENT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    if mode == "mediated":
        monkeypatch.setenv("AIOPS_AZURE_MCP_URL", "configured")
    agent = MicrosoftAgentFrameworkFoundryAgent(
        project_endpoint="https://example.invalid",
        agent_name="specialist",
        specialist_id="executive_summary" if mode == "executive" else "network",
        agent_factory=lambda **_kwargs: pytest.fail("unexpected provider I/O"),
    )

    with pytest.raises(FoundryAgentError) as error:
        asyncio.run(
            gold_grounding_specialist._answer_maf_findings_async(
                agent=agent,
                question="Summarize.",
                merged_context={},
                evidence_refs=set(),
                resource_ids=None,
                max_output_tokens=100,
            )
        )

    assert isinstance(error.value.__cause__, FoundryAgentError)


class _ProviderContext:
    def __init__(self, inventory_read_port) -> None:
        self._inventory_read_port = inventory_read_port

    def resolve_provider(self, name: str):
        if name != "inventory_read_port":
            raise AssertionError(name)
        return self._inventory_read_port


class _InventoryPort:
    def __init__(self, mapping: dict[str, dict[str, object] | None]) -> None:
        self.mapping = {key.casefold(): value for key, value in mapping.items()}
        self.calls: list[tuple[object, str]] = []

    def get_resource(self, scope, resource_id: str):
        self.calls.append((scope, resource_id))
        return self.mapping.get(resource_id.casefold())


def _default_provider_context() -> _ProviderContext:
    return _ProviderContext(
        _InventoryPort({
            _RESOURCE_ID: {
                "resource_id": _RESOURCE_ID,
                "subscription_id": "sub-1",
                "resource_group": "rg-1",
                "lifecycle_status": "active",
            }
        })
    )


class _Metrics:
    def __init__(self) -> None:
        self.inventory_conflict_calls = 0
        self.scope_violation_calls = 0
        self.query_calls: list[dict[str, object]] = []

    def record_inventory_conflict(self) -> None:
        self.inventory_conflict_calls += 1

    def record_scope_violation(self) -> None:
        self.scope_violation_calls += 1

    def record_query(
        self, *, degraded: bool, degraded_reason: str, citation_count: int, duration_ms: float
    ) -> None:
        self.query_calls.append(
            {
                "degraded": degraded,
                "degraded_reason": degraded_reason,
                "citation_count": citation_count,
                "duration_ms": duration_ms,
            }
        )


@pytest.fixture
def collected_inventory_conflicts(monkeypatch):
    collected = []
    original = gold_grounding_specialist._collect_inventory_conflicts

    def collect(**kwargs):
        conflicts = original(**kwargs)
        collected.extend(conflicts)
        return conflicts

    monkeypatch.setattr(gold_grounding_specialist, "_collect_inventory_conflicts", collect)
    return collected


def _assert_inventory_conflict_rejected(agent: _Agent) -> None:
    context = agent.calls[0]["context"]
    assert context["gold_grounding"] is None
    assert context["gold_grounding_degraded"] == "Gold grounding inventory conflicts detected"
    assert "gold_grounding_inventory_conflicts" not in context
    assert "Inventory is authoritative" in context["gold_grounding_inventory_conflict_notice"]
    assert "gold_grounding" not in agent.calls[0]["evidence_refs"]


def _finding_line(
    *,
    resource_ids: list[str] | None = None,
    citations: list[dict[str, object]] | None = None,
    summary: str = "gold finding",
    scope_ok: bool = True,
    degraded: bool = False,
    degraded_reason: str = "",
) -> str:
    payload = {
        "finding_id": "gold-finding-1",
        "resource_ids": resource_ids
        if resource_ids is not None
        else [_RESOURCE_ID],
        "citations": citations
        or [
            {
                "gold_table": "gold_business_service_health",
                "row_key": "row-1",
                "as_of": "2026-09-01T00:00:00Z",
                "confidence": 0.9,
            }
        ],
        "scope_ok": scope_ok,
        "degraded": degraded,
        "degraded_reason": degraded_reason,
        "summary": summary,
    }
    return GoldGroundedFinding.model_validate(payload).model_dump_json()


def test_successful_query_merges_gold_evidence_into_existing_context(monkeypatch) -> None:
    def fake_query_gold_grounding(**_kwargs):
        return {
            "isError": False,
            "content": [{"type": "text", "text": _finding_line()}],
        }

    _patch_gold_query(monkeypatch, fake_query_gold_grounding)
    agent = _Agent()
    ontology_context = {"findings": [{"summary": "ontology"}], "ontology_only": True}

    answer = asyncio.run(
        answer_with_gold_grounding(
            question="What is the health?",
            ontology_context=ontology_context,
            scope=_Scope(),
            agent=agent,
            effective_scope=Scope.unrestricted(),
        )
    )

    assert answer.text == "ok"
    call = agent.calls[0]
    merged_context = call["context"]
    assert isinstance(merged_context, dict)
    assert merged_context["ontology_only"] is True
    assert merged_context["gold_grounding"] is not None
    assert "gold_grounding" in call["evidence_refs"]


def test_gold_scope_cannot_store_a_caller_token() -> None:
    scope = GoldGroundingScope(
        fabric_workspace_id="workspace-id",
        gold_grounding_agent_id="agent-id",
        gold_grounding_tool_name="tool",
        evidence_refs=set(),
        resource_ids={_RESOURCE_ID},
    )
    assert not hasattr(scope, "fabric_delegated_token")
    with pytest.raises(TypeError, match="fabric_delegated_token"):
        GoldGroundingScope(
            fabric_workspace_id="workspace-id",
            gold_grounding_agent_id="agent-id",
            gold_grounding_tool_name="tool",
            fabric_delegated_token="private-caller-token",
            evidence_refs=set(),
            resource_ids={_RESOURCE_ID},
        )


def test_specialist_public_interface_injects_delegation_separately() -> None:
    signature = inspect.signature(_answer_with_gold_grounding)
    assert inspect.iscoroutinefunction(_answer_with_gold_grounding)
    assert "delegation" in signature.parameters
    assert "effective_scope" in signature.parameters
    assert "token" not in signature.parameters
    assert "fabric_delegated_token" not in signature.parameters
    assert signature.parameters["delegation"].default is None


def test_gold_query_succeeds_within_its_deadline(monkeypatch) -> None:
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {"content": [{"type": "text", "text": _finding_line()}]},
    )
    agent = _Agent()
    answer = asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={},
            scope=_Scope(),
            agent=agent,
            effective_scope=Scope.unrestricted(),
            gold_timeout_seconds=1,
        )
    )
    assert answer.text == "ok"
    assert agent.calls[0]["context"]["gold_grounding"] is not None
    assert agent.calls[0]["context"]["gold_grounding_degraded"] is None


def test_shared_environment_token_cannot_enable_gold_query(monkeypatch) -> None:
    monkeypatch.setenv("FABRIC_DELEGATED_TOKEN", "shared-token")
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: pytest.fail("A shared environment token must not be used"),
    )
    scope = _Scope()
    agent = _Agent()

    answer = asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=scope,
            agent=agent,
            effective_scope=Scope.unrestricted(),
            delegation=None,
        )
    )

    assert answer.text == "ok"
    assert gold_grounding_configured(scope) is True
    assert (
        agent.calls[0]["context"]["gold_grounding_degraded"]
        == "Gold grounding user delegation unavailable"
    )


def test_legacy_token_on_scope_cannot_enable_gold_query(monkeypatch) -> None:
    @dataclass(frozen=True)
    class _LegacyScope(_Scope):
        fabric_delegated_token: str = "PRIVATE_LEGACY_TOKEN"

    calls = _install_mcp_server(monkeypatch, None)
    agent = _Agent()
    asyncio.run(
        _answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_LegacyScope(),
            agent=agent,
            effective_scope=Scope.unrestricted(),
        )
    )
    context = agent.calls[0]["context"]
    assert context["gold_grounding"] is None
    assert context["gold_grounding_degraded"] == "Gold grounding user delegation unavailable"
    assert "PRIVATE_LEGACY_TOKEN" not in str(context)
    assert calls == []


def test_invalid_delegation_property_degrades_without_exposing_error(monkeypatch) -> None:
    class _InvalidDelegation:
        @property
        def get_fabric_token(self):
            raise RuntimeError("PRIVATE_DELEGATION_DETAIL")

    calls = _install_mcp_server(monkeypatch, None)
    agent = _Agent()
    asyncio.run(
        _answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            agent=agent,
            delegation=_InvalidDelegation(),
            provider_context=_default_provider_context(),
            effective_scope=Scope.unrestricted(),
        )
    )
    context = agent.calls[0]["context"]
    assert context["gold_grounding"] is None
    assert context["gold_grounding_degraded"] == "Gold grounding user delegation unavailable"
    assert "PRIVATE_DELEGATION_DETAIL" not in str(context)
    assert calls == []


@pytest.mark.parametrize("dimension", SCOPE_DIMENSIONS)
def test_narrowed_scope_fails_before_delegation_and_mcp(monkeypatch, dimension: str) -> None:
    calls = _install_mcp_server(monkeypatch, None)
    delegation = _Delegation()
    agent = _Agent()
    value = "sub-1" if dimension == "subscription" else "restricted"
    asyncio.run(
        _answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            agent=agent,
            delegation=delegation,
            effective_scope=Scope.from_mapping({dimension: [value]}),
        )
    )
    assert agent.calls[0]["context"]["gold_grounding"] is None
    assert delegation.calls == 0
    assert calls == []


def test_narrowed_scope_never_even_accesses_delegation(monkeypatch) -> None:
    class _TrapDelegation:
        touched = False

        @property
        def get_fabric_token(self):
            self.touched = True
            raise RuntimeError("credential access must not occur")

    delegation = _TrapDelegation()
    calls = _install_mcp_server(monkeypatch, None)
    agent = _Agent()
    asyncio.run(
        _answer_with_gold_grounding(
            question="What changed?",
            ontology_context={},
            scope=_Scope(),
            agent=agent,
            delegation=delegation,
            effective_scope=Scope.from_mapping({"subscription": ["sub-1"]}),
        )
    )
    assert delegation.touched is False
    assert calls == []
    assert agent.calls[0]["context"]["gold_grounding"] is None


def test_degraded_request_drops_stale_gold_context_and_evidence_refs(monkeypatch) -> None:
    calls = _install_mcp_server(monkeypatch, None)
    agent = _Agent()
    scope = replace(_Scope(), evidence_refs=frozenset({"ontology", "gold_grounding"}))
    asyncio.run(
        _answer_with_gold_grounding(
            question="What changed?",
            ontology_context={
                "findings": [{"summary": "ontology"}],
                "gold_grounding": {"findings": [{"summary": "STALE_GOLD"}]},
                "gold_grounding_degraded": "STALE_REASON",
                "gold_grounding_inventory_conflicts": [{"citation": "STALE_CITATION"}],
                "gold_grounding_inventory_conflict_notice": "STALE_NOTICE",
            },
            scope=scope,
            agent=agent,
            delegation=_Delegation(),
            effective_scope=Scope.from_mapping({"subscription": ["sub-1"]}),
        )
    )
    context = agent.calls[0]["context"]
    assert context["findings"] == [{"summary": "ontology"}]
    assert context["gold_grounding"] is None
    assert (
        context["gold_grounding_degraded"]
        == "Gold grounding source isolation unavailable for restricted scope"
    )
    assert "gold_grounding_inventory_conflicts" not in context
    assert "gold_grounding_inventory_conflict_notice" not in context
    assert "STALE_" not in str(context)
    assert agent.calls[0]["evidence_refs"] == {"ontology"}
    assert calls == []


def test_missing_agent_binding_reports_not_configured(monkeypatch) -> None:
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", "")
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: pytest.fail("query must not run without the agent binding"),
    )
    agent = _Agent()
    scope = replace(_Scope(), gold_grounding_agent_id="")
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={},
            scope=scope,
            agent=agent,
            effective_scope=Scope.unrestricted(),
        )
    )

    assert gold_grounding_configured(scope) is False
    assert agent.calls[0]["context"]["gold_grounding_degraded"] == "gold grounding not configured"


@pytest.mark.parametrize(
    ("workspace_id", "agent_id", "configured"),
    [
        (_WORKSPACE_ID, _AGENT_ID, True),
        ("", _AGENT_ID, False),
        (_WORKSPACE_ID, "", False),
    ],
)
def test_gold_configuration_reports_bindings_without_a_token(
    monkeypatch, workspace_id: str, agent_id: str, configured: bool
) -> None:
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", workspace_id)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", agent_id)
    monkeypatch.delenv("FABRIC_DELEGATED_TOKEN", raising=False)

    assert gold_grounding_configured(Scope.unrestricted()) is configured


@pytest.mark.parametrize(
    ("attribute", "unexpected"),
    [
        ("fabric_workspace_id", _OTHER_ID),
        ("gold_grounding_agent_id", _OTHER_ID),
        ("gold_grounding_tool_name", "DataAgent_unapproved"),
    ],
)
def test_gold_target_conflicting_with_setup_degrades_before_query(
    monkeypatch, attribute: str, unexpected: str
) -> None:
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", _WORKSPACE_ID)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", _AGENT_ID)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_TOOL_NAME", _TOOL_NAME)
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: pytest.fail("Conflicting targets must not reach Fabric"),
    )
    scope = replace(
        _Scope(
            fabric_workspace_id=_WORKSPACE_ID,
            gold_grounding_agent_id=_AGENT_ID,
            gold_grounding_tool_name=_TOOL_NAME,
        ),
        **{attribute: unexpected},
    )
    agent = _Agent()
    metrics = _Metrics()

    assert gold_grounding_configured(scope) is False
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=scope,
            agent=agent,
            effective_scope=Scope.unrestricted(),
            metrics=metrics,
        )
    )

    assert agent.calls[0]["context"]["gold_grounding"] is None
    assert (
        agent.calls[0]["context"]["gold_grounding_degraded"]
        == "Gold grounding target conflicts with setup"
    )
    assert metrics.query_calls[0]["degraded"] is True
    assert metrics.query_calls[0]["degraded_reason"] == "Gold grounding target conflicts with setup"


@pytest.mark.parametrize("env_name", ["FABRIC_WORKSPACE_ID", "FABRIC_GOLD_GROUNDING_AGENT_ID"])
def test_invalid_configured_gold_target_degrades_before_query(monkeypatch, env_name: str) -> None:
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", _WORKSPACE_ID)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", _AGENT_ID)
    monkeypatch.setenv(env_name, "not-a-fabric-uuid")
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: pytest.fail("Invalid setup targets must not reach Fabric"),
    )
    scope = _Scope(
        fabric_workspace_id=_WORKSPACE_ID,
        gold_grounding_agent_id=_AGENT_ID,
    )
    agent = _Agent()

    assert gold_grounding_configured(scope) is False
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={},
            scope=scope,
            agent=agent,
            effective_scope=Scope.unrestricted(),
        )
    )
    assert (
        agent.calls[0]["context"]["gold_grounding_degraded"]
        == "Gold grounding target conflicts with setup"
    )


def test_equivalent_setup_targets_allow_gold_query(monkeypatch) -> None:
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", _WORKSPACE_ID)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", _AGENT_ID)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_TOOL_NAME", _TOOL_NAME)
    calls = []

    def fake_query(**kwargs):
        calls.append(kwargs)
        return {"content": [{"type": "text", "text": _finding_line()}]}

    _patch_gold_query(monkeypatch, fake_query)
    scope = _Scope(
        fabric_workspace_id=_WORKSPACE_ID.upper(),
        gold_grounding_agent_id=_AGENT_ID.upper(),
        gold_grounding_tool_name=_TOOL_NAME,
    )
    agent = _Agent()

    assert gold_grounding_configured(scope) is True
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={},
            scope=scope,
            agent=agent,
            effective_scope=Scope.unrestricted(),
        )
    )
    assert len(calls) == 1
    assert agent.calls[0]["context"]["gold_grounding"] is not None


def test_gold_query_uses_the_request_scoped_delegation(monkeypatch) -> None:
    calls = []
    monkeypatch.setenv("FABRIC_DELEGATED_TOKEN", "shared-token")

    def fake_query(**kwargs):
        calls.append(kwargs)
        return {"content": [{"type": "text", "text": _finding_line()}]}

    _patch_gold_query(monkeypatch, fake_query)
    scope = _Scope()
    delegation = _Delegation()
    effective_scope = Scope.unrestricted()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={},
            scope=scope,
            agent=_Agent(),
            effective_scope=effective_scope,
            delegation=delegation,
        )
    )

    assert gold_grounding_configured(scope) is True
    assert calls[0]["delegation"] is delegation
    assert calls[0]["effective_scope"] is effective_scope
    assert "token" not in calls[0]
    assert "cancel_event" not in calls[0]
    assert delegation.calls == 0


def test_concurrent_requests_keep_delegations_isolated(monkeypatch) -> None:
    first = _Delegation("synthetic.first-user-token")
    second = _Delegation("synthetic.second-user-token")
    agents = [_Agent(), _Agent()]
    observed = []
    both_arrived = asyncio.Event()

    async def on_call(request, payload):
        observed.append(
            (request.headers["Authorization"], payload["params"]["arguments"]["prompt_text"])
        )
        if len(observed) == 2:
            both_arrived.set()
        await asyncio.wait_for(both_arrived.wait(), 1)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"content": [{"type": "text", "text": _finding_line()}]},
            },
        )

    calls = _install_mcp_server(monkeypatch, None, on_call=on_call)

    async def run() -> None:
        await asyncio.gather(
            answer_with_gold_grounding(
                question="first request",
                ontology_context={},
                scope=_Scope(),
                agent=agents[0],
                delegation=first,
                effective_scope=Scope.unrestricted(),
            ),
            answer_with_gold_grounding(
                question="second request",
                ontology_context={},
                scope=_Scope(),
                agent=agents[1],
                delegation=second,
                effective_scope=Scope.unrestricted(),
            ),
        )

    asyncio.run(run())
    assert first.calls == second.calls == 1
    assert calls.count("tools/call") == 2
    by_token = {authorization: prompt for authorization, prompt in observed}
    assert 'Question (JSON): "first request"' in by_token[f"Bearer {first.value}"]
    assert 'Question (JSON): "second request"' in by_token[f"Bearer {second.value}"]
    for agent in agents:
        assert agent.calls[0]["context"]["gold_grounding"] is not None
        assert first.value not in str(agent.calls)
        assert second.value not in str(agent.calls)


@pytest.mark.parametrize("configured_timeout", [None, 0.5])
def test_specialist_passes_the_remaining_bounded_deadline(monkeypatch, configured_timeout) -> None:
    calls = []

    async def fake_query(**kwargs):
        calls.append(kwargs)
        return {"content": [{"type": "text", "text": _finding_line()}]}

    _patch_gold_query(monkeypatch, fake_query)
    agent = _Agent()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={},
            scope=_Scope(),
            agent=agent,
            effective_scope=Scope.unrestricted(),
            gold_timeout_seconds=configured_timeout,
        )
    )
    budget = mcp.DEFAULT_DATA_AGENT_TIMEOUT_SECONDS if configured_timeout is None else configured_timeout
    assert 0 < calls[0]["timeout_seconds"] <= budget
    assert agent.calls[0]["context"]["gold_grounding"] is not None


def test_gold_query_requests_the_structured_contract_and_keeps_original_narration_question(
    monkeypatch,
) -> None:
    calls = []

    def fake_query(**kwargs):
        calls.append(kwargs)
        return {"content": [{"type": "text", "text": _finding_line()}]}

    _patch_gold_query(monkeypatch, fake_query)
    other_id = (
        "/subscriptions/sub-1/resourceGroups/rg-1/providers/"
        "Microsoft.Compute/virtualMachines/vm-b"
    )
    scope = replace(_Scope(), resource_ids=frozenset({_RESOURCE_ID, other_id}))
    question = 'What changed for "vm-a"?'
    agent = _Agent()
    asyncio.run(
        answer_with_gold_grounding(
            question=question,
            ontology_context={},
            scope=scope,
            agent=agent,
            effective_scope=Scope.unrestricted(),
        )
    )

    prompt = calls[0]["question"]
    assert f"Question (JSON): {json.dumps(question)}" in prompt
    expected_ids = sorted([_RESOURCE_ID.casefold(), other_id.casefold()])
    assert f"Target resource IDs (JSON): {json.dumps(expected_ids)}" in prompt
    assert 'degraded_reason must be the empty string "" and never null' in prompt
    for field in ("finding_id", "resource_ids", "citations", "gold_table", "row_key", "as_of"):
        assert field in prompt
    assert "delegated-token" not in prompt
    assert agent.calls[0]["question"] == question


@pytest.mark.parametrize("slow_stage", ["query", "parse", "validate", "inventory"])
def test_gold_prestage_does_not_block_event_loop(monkeypatch, slow_stage: str) -> None:
    started = threading.Event()
    release = threading.Event()
    release_query = asyncio.Event()

    def wait_for_event_loop() -> None:
        started.set()
        assert release.wait(timeout=2), f"event loop blocked during {slow_stage}"

    async def fake_query(**_kwargs):
        if slow_stage == "query":
            started.set()
            await release_query.wait()
        return {"content": [{"type": "text", "text": _finding_line()}]}

    def fake_parse(_result):
        if slow_stage == "parse":
            wait_for_event_loop()
        return [GoldGroundedFinding.model_validate_json(_finding_line())]

    def fake_validate(*_args):
        if slow_stage == "validate":
            wait_for_event_loop()

    class _BlockingInventory:
        def get_resource(self, _scope, _resource_id):
            wait_for_event_loop()

    _patch_gold_query(monkeypatch, fake_query)
    monkeypatch.setattr("operations.gold_grounding_specialist._parse_gold_findings", fake_parse)
    monkeypatch.setattr("operations.gold_grounding_specialist._validate_gold_scope", fake_validate)
    agent = _Agent()

    async def run() -> AgentAnswer:
        task = asyncio.create_task(
            answer_with_gold_grounding(
                question="What changed?",
                ontology_context={"findings": [{"summary": "ontology"}]},
                scope=_Scope(),
                agent=agent,
                effective_scope=Scope.unrestricted(),
                provider_context=_ProviderContext(_BlockingInventory())
                if slow_stage == "inventory"
                else _default_provider_context(),
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 1), f"{slow_stage} did not start"
            release_query.set()
            release.set()
            return await task
        finally:
            release_query.set()
            release.set()

    assert asyncio.run(run()).text == "ok"
    assert len(agent.calls) == 1


@pytest.mark.parametrize("slow_stage", ["query", "parse", "validate", "inventory"])
def test_gold_prestage_deadline_returns_ontology_without_waiting_for_worker(
    monkeypatch, slow_stage: str
) -> None:
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    cancellation_events = []
    original_retrieve = gold_grounding_specialist._retrieve_gold_findings

    def tracked_retrieve(result, resource_ids, cancel_event, *args):
        cancellation_events.append(cancel_event)
        return original_retrieve(result, resource_ids, cancel_event, *args)

    def wait_for_release() -> None:
        started.set()
        try:
            assert release.wait(timeout=5), f"test did not release {slow_stage}"
        finally:
            finished.set()

    async def fake_query(**_kwargs):
        if slow_stage == "query":
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                finished.set()
        return {"content": [{"type": "text", "text": _finding_line()}]}

    def fake_parse(_result):
        if slow_stage == "parse":
            wait_for_release()
        return [GoldGroundedFinding.model_validate_json(_finding_line())]

    def fake_validate(*_args):
        if slow_stage == "validate":
            wait_for_release()

    class _BlockingInventory:
        def get_resource(self, _scope, _resource_id):
            wait_for_release()

    _patch_gold_query(monkeypatch, fake_query)
    monkeypatch.setattr(gold_grounding_specialist, "_retrieve_gold_findings", tracked_retrieve)
    monkeypatch.setattr("operations.gold_grounding_specialist._parse_gold_findings", fake_parse)
    monkeypatch.setattr("operations.gold_grounding_specialist._validate_gold_scope", fake_validate)
    agent = _Agent()
    metrics = _Metrics()

    async def run() -> None:
        task = asyncio.create_task(
            answer_with_gold_grounding(
                question="What changed?",
                ontology_context={"findings": [{"summary": "ontology"}]},
                scope=_Scope(),
                effective_scope=Scope.unrestricted(),
                gold_timeout_seconds=0.1,
                agent=agent,
                metrics=metrics,
                provider_context=_ProviderContext(_BlockingInventory())
                if slow_stage == "inventory"
                else _default_provider_context(),
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 1), f"{slow_stage} did not start"
            answer = await asyncio.wait_for(asyncio.shield(task), timeout=1)
            assert answer.text == "ok"
            assert not release.is_set()
            if slow_stage != "query":
                assert cancellation_events and cancellation_events[0].is_set()
        finally:
            release.set()
        assert await asyncio.to_thread(finished.wait, 1), f"{slow_stage} did not finish"

    asyncio.run(run())
    context = agent.calls[0]["context"]
    assert context["findings"] == [{"summary": "ontology"}]
    assert context["gold_grounding"] is None
    assert context["gold_grounding_degraded"] == "Gold grounding deadline exceeded"
    assert metrics.query_calls[0]["degraded_reason"] == "Gold grounding deadline exceeded"


@pytest.mark.parametrize(("exit_mode", "limit"), [("deadline", 2), ("cancellation", 8)])
def test_gold_capacity_stays_reserved_until_timed_out_workers_finish(
    monkeypatch, exit_mode: str, limit: int
) -> None:
    assert gold_grounding_specialist._GOLD_GROUNDING_MAX_INFLIGHT == 8
    pool = ThreadPoolExecutor(max_workers=limit)
    slots = threading.BoundedSemaphore(limit)
    monkeypatch.setattr(gold_grounding_specialist, "_GOLD_GROUNDING_EXECUTOR", pool)
    monkeypatch.setattr(gold_grounding_specialist, "_GOLD_GROUNDING_SLOTS", slots)
    release = threading.Event()
    all_started = threading.Event()
    query_lock = threading.Lock()
    query_count = 0
    parse_count = 0
    original_parse = gold_grounding_specialist._parse_gold_findings

    async def fake_query(**_kwargs):
        nonlocal query_count
        query_count += 1
        return {"content": [{"type": "text", "text": _finding_line()}]}

    def fake_parse(result):
        nonlocal parse_count
        with query_lock:
            parse_count += 1
            if parse_count == limit:
                all_started.set()
        assert release.wait(timeout=5), "test did not release Gold workers"
        return original_parse(result)

    def wait_for_all_slots() -> None:
        acquired = 0
        try:
            for _ in range(limit):
                assert slots.acquire(timeout=2), "Gold worker capacity did not recover"
                acquired += 1
        finally:
            for _ in range(acquired):
                slots.release()

    _patch_gold_query(monkeypatch, fake_query)
    monkeypatch.setattr(gold_grounding_specialist, "_parse_gold_findings", fake_parse)

    async def run() -> None:
        tasks = [
            asyncio.create_task(
                answer_with_gold_grounding(
                    question="What changed?",
                    ontology_context={"findings": [{"summary": "ontology"}]},
                    scope=_Scope(),
                    effective_scope=Scope.unrestricted(),
                    gold_timeout_seconds=0.5 if exit_mode == "deadline" else None,
                    agent=_Agent(),
                )
            )
            for _ in range(limit)
        ]
        try:
            assert await asyncio.to_thread(all_started.wait, 2), "Gold workers did not start"
            if exit_mode == "cancellation":
                for task in tasks:
                    task.cancel()
                results = await asyncio.gather(*tasks, return_exceptions=True)
                assert all(isinstance(result, asyncio.CancelledError) for result in results)
            else:
                results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=2)
                assert all(result.text == "ok" for result in results)

            agent = _Agent()
            metrics = _Metrics()
            answer = await asyncio.wait_for(
                answer_with_gold_grounding(
                    question="What changed?",
                    ontology_context={"findings": [{"summary": "ontology"}]},
                    scope=_Scope(),
                    effective_scope=Scope.unrestricted(),
                    agent=agent,
                    metrics=metrics,
                ),
                timeout=1,
            )
            assert answer.text == "ok"
            assert query_count == limit
            assert agent.calls[0]["context"]["gold_grounding"] is None
            assert agent.calls[0]["context"]["gold_grounding_degraded"] == (
                "Gold grounding capacity exhausted"
            )
            assert metrics.query_calls[0]["degraded_reason"] == (
                "Gold grounding capacity exhausted"
            )
        finally:
            release.set()

        await asyncio.to_thread(wait_for_all_slots)
        recovered_agent = _Agent()
        recovered = await answer_with_gold_grounding(
            question="What changed?",
            ontology_context={},
            scope=_Scope(),
            effective_scope=Scope.unrestricted(),
            agent=recovered_agent,
        )
        assert recovered.text == "ok"
        assert recovered_agent.calls[0]["context"]["gold_grounding"] is not None
        assert query_count == limit + 1

    try:
        asyncio.run(run())
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_cancelled_async_query_releases_capacity_after_cleanup(monkeypatch) -> None:
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(gold_grounding_specialist, "_GOLD_GROUNDING_SLOTS", slots)
    started = asyncio.Event()
    query_count = 0

    async def fake_query(**_kwargs):
        nonlocal query_count
        query_count += 1
        if query_count == 1:
            started.set()
            await asyncio.Event().wait()
        return {"content": [{"type": "text", "text": _finding_line()}]}

    _patch_gold_query(monkeypatch, fake_query)

    async def run() -> None:
        first = asyncio.create_task(
            answer_with_gold_grounding(
                question="first",
                ontology_context={},
                scope=_Scope(),
                effective_scope=Scope.unrestricted(),
                agent=_Agent(),
            )
        )
        await asyncio.wait_for(started.wait(), 1)
        saturated_agent = _Agent()
        await answer_with_gold_grounding(
            question="second",
            ontology_context={},
            scope=_Scope(),
            effective_scope=Scope.unrestricted(),
            agent=saturated_agent,
        )
        assert saturated_agent.calls[0]["context"]["gold_grounding_degraded"] == (
            "Gold grounding capacity exhausted"
        )
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        recovered_agent = _Agent()
        await answer_with_gold_grounding(
            question="third",
            ontology_context={},
            scope=_Scope(),
            effective_scope=Scope.unrestricted(),
            agent=recovered_agent,
        )
        assert recovered_agent.calls[0]["context"]["gold_grounding"] is not None

    asyncio.run(run())
    assert query_count == 2
    assert slots.acquire(blocking=False)
    slots.release()


@pytest.mark.parametrize("slow_stage", ["query", "parse"])
def test_cancelled_gold_worker_skips_later_stages(monkeypatch, slow_stage: str) -> None:
    pool = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(gold_grounding_specialist, "_GOLD_GROUNDING_EXECUTOR", pool)
    monkeypatch.setattr(
        gold_grounding_specialist, "_GOLD_GROUNDING_SLOTS", threading.BoundedSemaphore(1)
    )
    started = threading.Event()
    release = threading.Event()
    stages = []

    def wait_for_release() -> None:
        started.set()
        assert release.wait(timeout=3), f"{slow_stage} was not released"

    async def fake_query(**_kwargs):
        stages.append("query")
        if slow_stage == "query":
            started.set()
            await asyncio.Event().wait()
        return {"content": [{"type": "text", "text": _finding_line()}]}

    def fake_parse(_result):
        stages.append("parse")
        if slow_stage == "parse":
            wait_for_release()
        return [GoldGroundedFinding.model_validate_json(_finding_line())]

    def fake_validate(*_args):
        stages.append("validate")

    _patch_gold_query(monkeypatch, fake_query)
    monkeypatch.setattr("operations.gold_grounding_specialist._parse_gold_findings", fake_parse)
    monkeypatch.setattr("operations.gold_grounding_specialist._validate_gold_scope", fake_validate)

    async def run() -> None:
        task = asyncio.create_task(
            answer_with_gold_grounding(
                question="What changed?",
                ontology_context={},
                scope=_Scope(),
                effective_scope=Scope.unrestricted(),
                agent=_Agent(),
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 1), f"{slow_stage} did not start"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()

    try:
        asyncio.run(run())
    finally:
        release.set()
        pool.shutdown(wait=True)

    assert stages == (["query"] if slow_stage == "query" else ["query", "parse"])


def test_gold_worker_pool_propagates_request_context(monkeypatch) -> None:
    request_context = contextvars.ContextVar("gold_request_context", default="missing")
    observed = []

    def fake_query(**_kwargs):
        observed.append(("query", request_context.get()))
        return {"content": [{"type": "text", "text": _finding_line()}]}

    original_parse = gold_grounding_specialist._parse_gold_findings

    def fake_parse(result):
        observed.append(("parse", request_context.get()))
        return original_parse(result)

    _patch_gold_query(monkeypatch, fake_query)
    monkeypatch.setattr(gold_grounding_specialist, "_parse_gold_findings", fake_parse)

    async def run() -> None:
        marker = request_context.set("request-bound")
        try:
            await answer_with_gold_grounding(
                question="What changed?",
                ontology_context={},
                scope=_Scope(),
                effective_scope=Scope.unrestricted(),
                agent=_Agent(),
            )
        finally:
            request_context.reset(marker)

    asyncio.run(run())
    assert observed == [("query", "request-bound"), ("parse", "request-bound")]


def test_gold_worker_submission_failure_does_not_consume_capacity(monkeypatch) -> None:
    slots = threading.BoundedSemaphore(1)

    class _UnavailableExecutor:
        def submit(self, *_args, **_kwargs):
            raise RuntimeError("worker unavailable")

    monkeypatch.setattr(gold_grounding_specialist, "_GOLD_GROUNDING_SLOTS", slots)
    monkeypatch.setattr(gold_grounding_specialist, "_GOLD_GROUNDING_EXECUTOR", _UnavailableExecutor())
    _patch_gold_query(
        monkeypatch, lambda **_kwargs: {"content": [{"type": "text", "text": _finding_line()}]}
    )
    agent = _Agent()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={},
            scope=_Scope(),
            effective_scope=Scope.unrestricted(),
            agent=agent,
        )
    )
    assert agent.calls[0]["context"]["gold_grounding_degraded"] == "Gold grounding unavailable"
    assert "worker unavailable" not in str(agent.calls)
    assert slots.acquire(blocking=False)
    slots.release()


def test_exhausted_gold_deadline_skips_the_fabric_query(monkeypatch) -> None:
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: pytest.fail("an exhausted deadline must not query Fabric"),
    )
    agent = _Agent()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            effective_scope=Scope.unrestricted(),
            gold_timeout_seconds=0,
            agent=agent,
        )
    )
    assert agent.calls[0]["context"]["gold_grounding_degraded"] == "Gold grounding deadline exceeded"


def test_deadline_exhausted_during_prompt_build_skips_the_query(monkeypatch) -> None:
    original = gold_grounding_specialist._structured_gold_question

    def slow_prompt(question, resource_ids):
        time.sleep(0.03)
        return original(question, resource_ids)

    monkeypatch.setattr(gold_grounding_specialist, "_structured_gold_question", slow_prompt)
    _patch_gold_query(monkeypatch, lambda **_kwargs: pytest.fail("deadline expired before query"))
    agent = _Agent()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            effective_scope=Scope.unrestricted(),
            gold_timeout_seconds=0.01,
            agent=agent,
        )
    )
    assert agent.calls[0]["context"]["gold_grounding"] is None
    assert agent.calls[0]["context"]["gold_grounding_degraded"] == "Gold grounding deadline exceeded"


def test_late_completed_gold_result_is_not_forwarded(monkeypatch) -> None:
    async def late_retrieval(**_kwargs):
        time.sleep(0.03)  # noqa: ASYNC251
        return "", {"findings": [{"summary": "late Gold evidence"}]}, []

    monkeypatch.setattr(gold_grounding_specialist, "_run_gold_retrieval", late_retrieval)
    agent = _Agent()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            effective_scope=Scope.unrestricted(),
            gold_timeout_seconds=0.01,
            agent=agent,
        )
    )
    context = agent.calls[0]["context"]
    assert context["gold_grounding"] is None
    assert context["gold_grounding_degraded"] == "Gold grounding deadline exceeded"
    assert "late Gold evidence" not in str(context)


@pytest.mark.parametrize("invalid_timeout", [-1, float("nan"), float("inf"), True, "bad", 10**1000])
def test_invalid_gold_deadlines_fail_explicitly(invalid_timeout) -> None:
    with pytest.raises(ValueError, match="Gold grounding timeout"):
        asyncio.run(
            answer_with_gold_grounding(
                question="What changed?",
                ontology_context={},
                scope=_Scope(),
                effective_scope=Scope.unrestricted(),
                gold_timeout_seconds=invalid_timeout,
                agent=_Agent(),
            )
        )


def test_unrelated_timeout_is_not_reported_as_gold_deadline(monkeypatch) -> None:
    def fail_query(**_kwargs):
        raise TimeoutError("unexpected failure")

    _patch_gold_query(monkeypatch, fail_query)
    agent = _Agent()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={},
            scope=_Scope(),
            effective_scope=Scope.unrestricted(),
            gold_timeout_seconds=1,
            agent=agent,
        )
    )
    assert agent.calls[0]["context"]["gold_grounding_degraded"] == "Gold grounding unavailable"
    assert "unexpected failure" not in str(agent.calls)


@pytest.mark.parametrize("slow_stage", ["query", "parse", "validate", "inventory"])
def test_cancelling_gold_prestage_does_not_start_narration(monkeypatch, slow_stage: str) -> None:
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def wait_for_cancellation() -> None:
        started.set()
        try:
            assert release.wait(timeout=2), f"test did not release {slow_stage}"
        finally:
            finished.set()

    async def fake_query(**_kwargs):
        if slow_stage == "query":
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                finished.set()
        return {"content": [{"type": "text", "text": _finding_line()}]}

    def fake_parse(_result):
        if slow_stage == "parse":
            wait_for_cancellation()
        return [GoldGroundedFinding.model_validate_json(_finding_line())]

    def fake_validate(*_args):
        if slow_stage == "validate":
            wait_for_cancellation()

    class _BlockingInventory:
        def get_resource(self, _scope, _resource_id):
            wait_for_cancellation()

    _patch_gold_query(monkeypatch, fake_query)
    monkeypatch.setattr("operations.gold_grounding_specialist._parse_gold_findings", fake_parse)
    monkeypatch.setattr("operations.gold_grounding_specialist._validate_gold_scope", fake_validate)
    agent = _Agent()
    metrics = _Metrics()

    async def run() -> None:
        task = asyncio.create_task(
            answer_with_gold_grounding(
                question="What changed?",
                ontology_context={"findings": [{"summary": "ontology"}]},
                scope=_Scope(),
                agent=agent,
                metrics=metrics,
                effective_scope=Scope.unrestricted(),
                provider_context=_ProviderContext(_BlockingInventory())
                if slow_stage == "inventory"
                else _default_provider_context(),
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 1), f"{slow_stage} did not start"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
        assert await asyncio.to_thread(finished.wait, 1), f"{slow_stage} did not finish"

    asyncio.run(run())
    assert agent.calls == []
    assert metrics.query_calls == []


def test_cancelled_prestage_does_not_retry_inflight_query(monkeypatch) -> None:
    started = threading.Event()
    worker_finished = threading.Event()
    attempts = 0

    async def fake_call(_request, _payload):
        nonlocal attempts
        attempts += 1
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            worker_finished.set()

    calls = _install_mcp_server(monkeypatch, None, on_call=fake_call)
    agent = _Agent()

    async def run() -> None:
        task = asyncio.create_task(
            answer_with_gold_grounding(
                question="What changed?",
                ontology_context={"findings": [{"summary": "ontology"}]},
                scope=_Scope(),
                agent=agent,
                effective_scope=Scope.unrestricted(),
            )
        )
        assert await asyncio.to_thread(started.wait, 1), "HTTP request did not start"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await asyncio.to_thread(worker_finished.wait, 2), "query did not finish"

    asyncio.run(run())
    assert attempts == 1
    assert calls[-2:] == ["notifications/cancelled", "DELETE"]
    assert agent.calls == []


def test_cancelled_delegation_never_starts_network_or_narration(monkeypatch) -> None:
    started = asyncio.Event()
    stopped = asyncio.Event()

    class _SlowDelegation:
        async def get_fabric_token(self) -> str:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
            return "synthetic.delegated-user-token"

    calls = _install_mcp_server(monkeypatch, None)
    agent = _Agent()

    async def run() -> None:
        task = asyncio.create_task(
            _answer_with_gold_grounding(
                question="What changed?",
                ontology_context={},
                scope=_Scope(),
                agent=agent,
                delegation=_SlowDelegation(),
                provider_context=_default_provider_context(),
                effective_scope=Scope.unrestricted(),
            )
        )
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stopped.is_set()

    asyncio.run(run())
    assert calls == []
    assert agent.calls == []


@pytest.mark.parametrize("exit_mode", ["deadline", "cancellation"])
def test_cancelled_inventory_check_skips_subsequent_reads(monkeypatch, exit_mode: str) -> None:
    resource_b = _RESOURCE_ID[:-4] + "vm-b"
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    inventory_calls = []
    pool = ThreadPoolExecutor(max_workers=1)
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(gold_grounding_specialist, "_GOLD_GROUNDING_EXECUTOR", pool)
    monkeypatch.setattr(gold_grounding_specialist, "_GOLD_GROUNDING_SLOTS", slots)

    class _BlockingInventory:
        def get_resource(self, _scope, resource_id):
            inventory_calls.append(resource_id)
            started.set()
            try:
                assert release.wait(2)
            finally:
                finished.set()

    citations = [
        {
            "gold_table": "ontology_entities",
            "row_key": resource_id,
            "as_of": "2026-09-01T00:00:00Z",
            "confidence": 0.9,
        }
        for resource_id in (_RESOURCE_ID, resource_b)
    ]
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {
            "content": [{
                "type": "text",
                "text": _finding_line(resource_ids=[_RESOURCE_ID, resource_b], citations=citations),
            }]
        },
    )
    agent = _Agent()

    async def run() -> None:
        task = asyncio.create_task(
            answer_with_gold_grounding(
                question="What changed?",
                ontology_context={},
                scope=_Scope(resource_ids=frozenset({_RESOURCE_ID, resource_b})),
                agent=agent,
                effective_scope=Scope.unrestricted(),
                provider_context=_ProviderContext(_BlockingInventory()),
                gold_timeout_seconds=0.1 if exit_mode == "deadline" else 2,
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 1)
            if exit_mode == "cancellation":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert agent.calls == []
            else:
                await asyncio.wait_for(task, 1)
                assert agent.calls[0]["context"]["gold_grounding"] is None
                assert agent.calls[0]["context"]["gold_grounding_degraded"] == (
                    "Gold grounding deadline exceeded"
                )
        finally:
            release.set()
        assert await asyncio.to_thread(finished.wait, 1)

    try:
        asyncio.run(run())
    finally:
        release.set()
        pool.shutdown(wait=True)
    assert inventory_calls == [_RESOURCE_ID]
    assert slots.acquire(blocking=False)
    slots.release()


def test_gold_unavailable_degrades_without_breaking_ontology_answer(monkeypatch) -> None:
    def fake_query_gold_grounding(**_kwargs):
        raise GoldGroundingUnavailable("mcp unavailable")

    _patch_gold_query(monkeypatch, fake_query_gold_grounding)
    agent = _Agent()
    ontology_context = {"findings": [{"summary": "ontology-still-present"}]}

    answer = asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context=ontology_context,
            scope=_Scope(),
            agent=agent,
            effective_scope=Scope.unrestricted(),
        )
    )

    assert answer.text == "ok"
    call = agent.calls[0]
    merged_context = call["context"]
    assert merged_context["findings"] == ontology_context["findings"]
    assert merged_context["gold_grounding_degraded"] == "Gold grounding unavailable"


def test_unknown_gold_error_never_reaches_narration_or_metrics(monkeypatch) -> None:
    def fake_query(**_kwargs):
        raise GoldGroundingUnavailable(
            "PRIVATE_PROVIDER_DETAIL synthetic.delegated-user-token"
        )

    _patch_gold_query(monkeypatch, fake_query)
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            effective_scope=Scope.unrestricted(),
        )
    )
    context = agent.calls[0]["context"]
    assert context["gold_grounding"] is None
    assert context["gold_grounding_degraded"] == "Gold grounding unavailable"
    assert "PRIVATE_PROVIDER_DETAIL" not in str(agent.calls)
    assert "synthetic.delegated-user-token" not in str(agent.calls)
    assert "PRIVATE_PROVIDER_DETAIL" not in str(metrics.query_calls)
    assert "synthetic.delegated-user-token" not in str(metrics.query_calls)


def test_untrusted_gold_failure_message_subclass_is_not_rendered(monkeypatch) -> None:
    class _MaliciousMessage(str):
        def __hash__(self) -> int:
            raise RuntimeError("PRIVATE_PROVIDER_DETAIL")

    def fake_query(**_kwargs):
        raise GoldGroundingUnavailable(_MaliciousMessage("untrusted"))

    _patch_gold_query(monkeypatch, fake_query)
    agent = _Agent()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={},
            scope=_Scope(),
            agent=agent,
            effective_scope=Scope.unrestricted(),
        )
    )
    assert agent.calls[0]["context"]["gold_grounding_degraded"] == "Gold grounding unavailable"
    assert "PRIVATE_PROVIDER_DETAIL" not in str(agent.calls)


def test_cross_region_storage_policy_degrades_without_exposing_provider_details(monkeypatch) -> None:
    calls = _install_mcp_server(
        monkeypatch,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "error": {
                "code": -32003,
                "message": "OpenAI usage disallowed: DisallowedForStoreDataCrossGeo",
            },
        },
    )
    agent = _Agent()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            agent=agent,
            effective_scope=Scope.unrestricted(),
        )
    )

    context = agent.calls[0]["context"]
    assert context["findings"] == [{"summary": "ontology"}]
    assert context["gold_grounding"] is None
    assert context["gold_grounding_degraded"] == "Gold-grounding MCP protocol error"
    assert "DisallowedForStoreDataCrossGeo" not in str(context)
    assert calls.count("tools/call") == 1


@pytest.mark.parametrize(
    ("status_code", "reason"),
    [
        (401, "Fabric Data Agent authentication failed (HTTP 401)"),
        (403, "Fabric Data Agent access denied (HTTP 403)"),
    ],
)
def test_authentication_failures_degrade_without_retry_or_secrets(
    monkeypatch, status_code: int, reason: str
) -> None:
    async def on_call(_request, _payload):
        return httpx.Response(status_code, json={"detail": "PRIVATE_PROVIDER_DETAIL"})

    calls = _install_mcp_server(monkeypatch, None, on_call=on_call)
    agent = _Agent()
    metrics = _Metrics()
    delegation = _Delegation()
    asyncio.run(
        _answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            delegation=delegation,
            provider_context=_default_provider_context(),
            effective_scope=Scope.unrestricted(),
        )
    )
    context = agent.calls[0]["context"]
    assert context["gold_grounding"] is None
    assert context["gold_grounding_degraded"] == reason
    assert metrics.query_calls[0]["degraded_reason"] == reason
    assert "PRIVATE_PROVIDER_DETAIL" not in str(agent.calls)
    assert delegation.value not in str(agent.calls)
    assert "PRIVATE_PROVIDER_DETAIL" not in str(metrics.query_calls)
    assert delegation.calls == 1
    assert calls.count("tools/call") == 1


@pytest.mark.parametrize(
    "invalid_finding",
    [
        _finding_line(
            resource_ids=[
                "/subscriptions/sub-2/resourceGroups/rg-2/providers/Microsoft.Compute/virtualMachines/vm-b"
            ],
            summary="PRIVATE_SCOPE_DETAIL",
        ),
        _finding_line(scope_ok=False, summary="PRIVATE_SCOPE_DETAIL"),
        _finding_line(resource_ids=[], summary="PRIVATE_SCOPE_DETAIL"),
    ],
)
def test_out_of_scope_gold_batch_never_reaches_narration(monkeypatch, invalid_finding) -> None:
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {
            "content": [{"type": "text", "text": f"{_finding_line()}\n{invalid_finding}"}]
        },
    )
    agent = _Agent()
    metrics = _Metrics()
    ontology_context = {"findings": [{"summary": "ontology-still-present"}]}

    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context=ontology_context,
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            effective_scope=Scope.unrestricted(),
        )
    )

    call = agent.calls[0]
    merged_context = call["context"]
    assert merged_context["findings"] == ontology_context["findings"]
    assert merged_context["gold_grounding"] is None
    assert merged_context["gold_grounding_degraded"] == "Gold evidence outside authorized scope"
    assert "PRIVATE_SCOPE_DETAIL" not in str(merged_context)
    assert "sub-2" not in str(merged_context)
    assert "gold_grounding" not in call["evidence_refs"]
    assert metrics.scope_violation_calls == 1
    assert metrics.query_calls[0]["degraded"] is True
    assert metrics.query_calls[0]["citation_count"] == 0


@pytest.mark.parametrize(
    "resource_ids",
    [
        frozenset(),
        frozenset({" "}),
        frozenset({_RESOURCE_ID, " "}),
        frozenset({f" {_RESOURCE_ID} "}),
    ],
)
def test_missing_gold_scope_skips_query_and_preserves_ontology(monkeypatch, resource_ids) -> None:
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: pytest.fail("query must not run without an authorized resource set"),
    )
    agent = _Agent()
    metrics = _Metrics()
    ontology_context = {"findings": [{"summary": "ontology-still-present"}]}

    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context=ontology_context,
            scope=_Scope(resource_ids=resource_ids),
            agent=agent,
            metrics=metrics,
            effective_scope=Scope.unrestricted(),
        )
    )

    merged_context = agent.calls[0]["context"]
    assert merged_context["findings"] == ontology_context["findings"]
    assert merged_context["gold_grounding"] is None
    assert merged_context["gold_grounding_degraded"] == "Gold grounding scope unavailable"
    assert metrics.scope_violation_calls == 0
    assert metrics.query_calls[0]["degraded"] is True


def test_gold_scope_comparison_uses_case_insensitive_arm_identity(monkeypatch) -> None:
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {
            "content": [{
                "type": "text",
                "text": _finding_line(resource_ids=[
                    (
                        "/SUBSCRIPTIONS/SUB-1/RESOURCEGROUPS/RG-1/PROVIDERS/"
                        "MICROSOFT.COMPUTE/VIRTUALMACHINES/VM-A"
                    )
                ]),
            }]
        },
    )
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": []},
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            effective_scope=Scope.unrestricted(),
        )
    )
    assert agent.calls[0]["context"]["gold_grounding"] is not None
    assert agent.calls[0]["context"]["gold_grounding_degraded"] is None
    assert metrics.scope_violation_calls == 0


@pytest.mark.parametrize(
    "effective_scope",
    [
        Scope.from_mapping({"subscription": ["sub-2"]}),
        Scope.from_mapping({"subscription": ["sub-1"]}).intersect(
            Scope.from_mapping({"subscription": ["sub-2"]})
        ),
        object(),
    ],
)
def test_effective_scope_mismatch_prevents_gold_query(monkeypatch, effective_scope) -> None:
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: pytest.fail("query must not run outside the effective scope"),
    )
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": []},
            scope=_Scope(),
            effective_scope=effective_scope,
            agent=agent,
            metrics=metrics,
        )
    )
    assert agent.calls[0]["context"]["gold_grounding"] is None
    assert agent.calls[0]["context"]["gold_grounding_degraded"] == "Gold grounding scope unavailable"
    assert metrics.scope_violation_calls == 0


@pytest.mark.parametrize(
    "dimension",
    [dimension for dimension in SCOPE_DIMENSIONS if dimension != "subscription"],
)
def test_unverifiable_effective_scope_dimension_prevents_gold_query(monkeypatch, dimension) -> None:
    queries = []

    def fake_query(**kwargs):
        queries.append(kwargs)
        return {"content": [{"type": "text", "text": _finding_line()}]}

    _patch_gold_query(monkeypatch, fake_query)
    agent = _Agent()
    metrics = _Metrics()
    ontology_context = {"findings": [{"summary": "ontology-still-present"}]}
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context=ontology_context,
            scope=_Scope(),
            effective_scope=Scope.from_mapping(
                {"subscription": ["sub-1"], dimension: ["authorized-value"]}
            ),
            agent=agent,
            metrics=metrics,
        )
    )

    assert queries == []
    merged_context = agent.calls[0]["context"]
    assert merged_context["findings"] == ontology_context["findings"]
    assert merged_context["gold_grounding"] is None
    assert merged_context["gold_grounding_degraded"] == "Gold grounding scope unavailable"
    assert metrics.query_calls[0]["degraded"] is True


def test_unrestricted_effective_scope_allows_gold_query(monkeypatch) -> None:
    queries = []

    def fake_query(**kwargs):
        queries.append(kwargs)
        return {"content": [{"type": "text", "text": _finding_line()}]}

    _patch_gold_query(monkeypatch, fake_query)
    agent = _Agent()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": []},
            scope=_Scope(),
            effective_scope=Scope.unrestricted(),
            agent=agent,
        )
    )

    assert len(queries) == 1
    assert agent.calls[0]["context"]["gold_grounding"] is not None
    assert agent.calls[0]["context"]["gold_grounding_degraded"] is None


@pytest.mark.parametrize(
    "effective_scope",
    [None, Scope.from_mapping({"subscription": ["SUB-1"]})],
    ids=["missing", "restricted"],
)
def test_missing_or_restricted_effective_scope_cannot_query_gold(monkeypatch, effective_scope) -> None:
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: pytest.fail("unverified source scope must not reach Fabric"),
    )
    agent = _Agent()
    metrics = _Metrics()
    scope_argument = {} if effective_scope is None else {"effective_scope": effective_scope}
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            **scope_argument,
        )
    )

    expected_reason = (
        "Gold grounding effective scope unavailable"
        if effective_scope is None
        else "Gold grounding source isolation unavailable for restricted scope"
    )
    merged_context = agent.calls[0]["context"]
    assert merged_context["findings"] == [{"summary": "ontology"}]
    assert merged_context["gold_grounding"] is None
    assert merged_context["gold_grounding_degraded"] == expected_reason
    assert metrics.query_calls[0]["degraded"] is True
    assert metrics.query_calls[0]["degraded_reason"] == expected_reason


@pytest.mark.parametrize("stage", ["query", "parse", "inventory"])
def test_scope_revocation_during_gold_processing_discards_evidence(monkeypatch, stage: str) -> None:
    effective_scope = Scope.unrestricted()
    original_parse = gold_grounding_specialist._parse_gold_findings

    def revoke_scope() -> None:
        effective_scope.dimensions["subscription"] = frozenset({"other"})  # type: ignore[index]

    async def fake_query(**_kwargs):
        if stage == "query":
            revoke_scope()
        return {"content": [{"type": "text", "text": _finding_line()}]}

    def fake_parse(result):
        findings = original_parse(result)
        if stage == "parse":
            revoke_scope()
        return findings

    class _RevokingInventory:
        def get_resource(self, _scope, _resource_id):
            revoke_scope()

    _patch_gold_query(monkeypatch, fake_query)
    monkeypatch.setattr(gold_grounding_specialist, "_parse_gold_findings", fake_parse)
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            effective_scope=effective_scope,
            provider_context=_ProviderContext(_RevokingInventory())
            if stage == "inventory"
            else _default_provider_context(),
        )
    )
    context = agent.calls[0]["context"]
    assert context["findings"] == [{"summary": "ontology"}]
    assert context["gold_grounding"] is None
    assert (
        context["gold_grounding_degraded"]
        == "Gold grounding source isolation unavailable for restricted scope"
    )
    assert "gold_grounding" not in agent.calls[0]["evidence_refs"]
    assert metrics.query_calls[0]["citation_count"] == 0


def test_inventory_failure_degrades_without_exposing_provider_details(monkeypatch) -> None:
    class _FailingInventory:
        def get_resource(self, _scope, _resource_id):
            raise RuntimeError("PRIVATE_INVENTORY_DETAIL synthetic.delegated-user-token")

    _patch_gold_query(
        monkeypatch, lambda **_kwargs: {"content": [{"type": "text", "text": _finding_line()}]}
    )
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            effective_scope=Scope.unrestricted(),
            provider_context=_ProviderContext(_FailingInventory()),
        )
    )
    context = agent.calls[0]["context"]
    assert context["gold_grounding"] is None
    assert context["gold_grounding_degraded"] == "Gold grounding inventory validation unavailable"
    assert "PRIVATE_INVENTORY_DETAIL" not in str(agent.calls)
    assert "synthetic.delegated-user-token" not in str(agent.calls)
    assert "PRIVATE_INVENTORY_DETAIL" not in str(metrics.query_calls)
    assert "synthetic.delegated-user-token" not in str(metrics.query_calls)


def test_missing_inventory_context_skips_delegation_and_preserves_ontology(monkeypatch) -> None:
    calls = _install_mcp_server(monkeypatch, None)
    delegation = _Delegation()
    agent = _Agent()
    metrics = _Metrics()
    scope = replace(_Scope(), evidence_refs=frozenset({"ontology", "gold_grounding"}))

    asyncio.run(
        _answer_with_gold_grounding(
            question="What changed?",
            ontology_context={
                "findings": [{"summary": "ontology"}],
                "gold_grounding": {"findings": [{"summary": "STALE_GOLD"}]},
            },
            scope=scope,
            agent=agent,
            delegation=delegation,
            effective_scope=Scope.unrestricted(),
            metrics=metrics,
        )
    )

    context = agent.calls[0]["context"]
    assert context["findings"] == [{"summary": "ontology"}]
    assert context["gold_grounding"] is None
    assert context["gold_grounding_degraded"] == "Gold grounding inventory validation unavailable"
    assert "STALE_GOLD" not in str(context)
    assert agent.calls[0]["evidence_refs"] == {"ontology"}
    assert metrics.query_calls[0]["degraded_reason"] == context["gold_grounding_degraded"]
    assert delegation.calls == 0
    assert calls == []


@pytest.mark.parametrize("provider_kind", ["missing", "invalid", "resolver_error"])
def test_unavailable_inventory_provider_cannot_forward_gold(monkeypatch, provider_kind: str) -> None:
    class _FailingProviderContext:
        def resolve_provider(self, _name):
            raise RuntimeError("PRIVATE_INVENTORY_DETAIL")

    provider_context = {
        "missing": _ProviderContext(None),
        "invalid": _ProviderContext(object()),
        "resolver_error": _FailingProviderContext(),
    }[provider_kind]
    calls = _install_mcp_server(monkeypatch, None)
    agent = _Agent()
    metrics = _Metrics()
    delegation = _Delegation()

    asyncio.run(
        _answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            agent=agent,
            delegation=delegation,
            effective_scope=Scope.unrestricted(),
            provider_context=provider_context,
            metrics=metrics,
        )
    )

    context = agent.calls[0]["context"]
    assert context["findings"] == [{"summary": "ontology"}]
    assert context["gold_grounding"] is None
    assert context["gold_grounding_degraded"] == "Gold grounding inventory validation unavailable"
    assert "gold_grounding" not in agent.calls[0]["evidence_refs"]
    assert metrics.query_calls[0]["degraded_reason"] == context["gold_grounding_degraded"]
    assert "PRIVATE_INVENTORY_DETAIL" not in str(agent.calls)
    assert "PRIVATE_INVENTORY_DETAIL" not in str(metrics.query_calls)
    assert delegation.calls == 0
    assert calls == []


def test_inventory_provider_is_resolved_once_before_the_data_agent(monkeypatch) -> None:
    inventory = _default_provider_context().resolve_provider("inventory_read_port")

    class _ChangingProviderContext:
        calls = 0

        def resolve_provider(self, _name):
            self.calls += 1
            return inventory if self.calls == 1 else None

    provider_context = _ChangingProviderContext()
    _patch_gold_query(
        monkeypatch, lambda **_kwargs: {"content": [{"type": "text", "text": _finding_line()}]}
    )
    agent = _Agent()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            agent=agent,
            effective_scope=Scope.unrestricted(),
            provider_context=provider_context,
        )
    )

    assert provider_context.calls == 1
    assert agent.calls[0]["context"]["gold_grounding"]["findings"]


def test_blocked_inventory_preflight_obeys_deadline_and_retains_capacity(monkeypatch) -> None:
    started = threading.Event()
    release = threading.Event()
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(gold_grounding_specialist, "_GOLD_GROUNDING_SLOTS", slots)
    calls = _install_mcp_server(monkeypatch, None)
    delegation = _Delegation()
    agent = _Agent()

    class _BlockingProviderContext:
        def resolve_provider(self, _name):
            started.set()
            release.wait(timeout=2)
            return _default_provider_context().resolve_provider("inventory_read_port")

    async def exercise() -> None:
        task = asyncio.create_task(
            _answer_with_gold_grounding(
                question="What changed?",
                ontology_context={"findings": [{"summary": "ontology"}]},
                scope=_Scope(),
                agent=agent,
                delegation=delegation,
                effective_scope=Scope.unrestricted(),
                provider_context=_BlockingProviderContext(),
                gold_timeout_seconds=0.1,
            )
        )
        assert await asyncio.to_thread(started.wait, 1)
        await task
        assert agent.calls[0]["context"]["gold_grounding_degraded"] == (
            "Gold grounding deadline exceeded"
        )
        assert delegation.calls == 0
        assert calls == []
        assert not slots.acquire(blocking=False)
        release.set()
        assert await asyncio.to_thread(slots.acquire, True, 1)
        slots.release()

    try:
        asyncio.run(exercise())
    finally:
        release.set()


@pytest.mark.parametrize("over_limit", [False, True])
def test_gold_response_text_byte_limit_is_exact(over_limit: bool) -> None:
    line = _finding_line()
    limit = gold_grounding_specialist.MAX_SNAPSHOT_BYTES
    text = line + " " * (limit - len(line.encode("utf-8")) + int(over_limit))
    assert len(text.encode("utf-8")) == limit + int(over_limit)

    if over_limit:
        with pytest.raises(GoldGroundingUnavailable, match="evidence limit exceeded"):
            gold_grounding_specialist._parse_gold_findings(
                {"content": [{"type": "text", "text": text}]}
            )
    else:
        assert len(
            gold_grounding_specialist._parse_gold_findings(
                {"content": [{"type": "text", "text": text}]}
            )
        ) == 1


@pytest.mark.parametrize("over_limit", [False, True])
def test_gold_response_multibyte_limit_is_exact(over_limit: bool) -> None:
    line = _finding_line()
    remaining = gold_grounding_specialist.MAX_SNAPSHOT_BYTES - len(line.encode("utf-8"))
    text = line + "\N{NO-BREAK SPACE}" * (remaining // 2) + " " * (
        remaining % 2 + int(over_limit)
    )
    assert len(text.encode("utf-8")) == (
        gold_grounding_specialist.MAX_SNAPSHOT_BYTES + int(over_limit)
    )

    if over_limit:
        with pytest.raises(GoldGroundingUnavailable, match="evidence limit exceeded"):
            gold_grounding_specialist._parse_gold_findings({"content": [text]})
    else:
        assert len(gold_grounding_specialist._parse_gold_findings({"content": [text]})) == 1


@pytest.mark.parametrize("over_limit", [False, True])
def test_gold_response_counts_separators_between_content_rows(over_limit: bool) -> None:
    line = _finding_line()
    remaining = gold_grounding_specialist.MAX_SNAPSHOT_BYTES - len(line.encode("utf-8"))
    second = "note" + " " * (remaining - len("note") - 1 + int(over_limit))
    assert len(f"{line}\n{second}".encode()) == (
        gold_grounding_specialist.MAX_SNAPSHOT_BYTES + int(over_limit)
    )

    if over_limit:
        with pytest.raises(GoldGroundingUnavailable, match="evidence limit exceeded"):
            gold_grounding_specialist._parse_gold_findings({"content": [line, second]})
    else:
        assert len(
            gold_grounding_specialist._parse_gold_findings({"content": [line, second]})
        ) == 1


def test_gold_response_rejects_oversized_text_before_processing_it() -> None:
    class _UnprocessedText(str):
        def strip(self, *_args, **_kwargs):
            pytest.fail("oversized response was stripped")

        def isspace(self):
            pytest.fail("oversized response was scanned")

        def encode(self, *_args, **_kwargs):
            pytest.fail("oversized response was encoded")

    text = _UnprocessedText("x" * (gold_grounding_specialist.MAX_SNAPSHOT_BYTES + 1))
    with pytest.raises(GoldGroundingUnavailable, match="evidence limit exceeded"):
        gold_grounding_specialist._parse_gold_findings({"content": [{"text": text}]})


@pytest.mark.parametrize("aggregate", [False, True])
def test_gold_response_rejects_oversized_ignored_whitespace(aggregate: bool) -> None:
    limit = gold_grounding_specialist.MAX_SNAPSHOT_BYTES
    if aggregate:
        content = [" " * (limit // 2), " " * (limit // 2), _finding_line()]
    else:
        content = [" " * (limit + 1), _finding_line()]

    with pytest.raises(GoldGroundingUnavailable, match="evidence limit exceeded"):
        gold_grounding_specialist._parse_gold_findings({"content": content})


def test_gold_response_rejects_too_many_rows_before_iteration() -> None:
    class _UnprocessedRows(list):
        def __iter__(self):
            pytest.fail("oversized response rows were iterated")

    rows = _UnprocessedRows([None] * (gold_grounding_specialist.MAX_SNAPSHOT_BYTES + 1))
    with pytest.raises(GoldGroundingUnavailable, match="evidence limit exceeded"):
        gold_grounding_specialist._parse_gold_findings({"content": rows})


def test_gold_response_rejects_rows_added_after_the_initial_count(monkeypatch) -> None:
    class _GrowingRows(list):
        def __iter__(self):
            yield from [None] * 5

    monkeypatch.setattr(gold_grounding_specialist, "MAX_SNAPSHOT_BYTES", 4)
    with pytest.raises(GoldGroundingUnavailable, match="evidence limit exceeded"):
        gold_grounding_specialist._parse_gold_findings({"content": _GrowingRows([None])})


def test_gold_response_invalid_utf8_fails_as_unparseable() -> None:
    with pytest.raises(GoldGroundingUnavailable, match="unparseable Gold evidence"):
        gold_grounding_specialist._parse_gold_findings({"content": ["\ud800"]})


@pytest.mark.parametrize("over_limit", [False, True])
def test_gold_citation_limit_rejects_whole_batch_before_inventory(
    monkeypatch, over_limit: bool
) -> None:
    limit = gold_grounding_specialist.MAX_RETAINED_CITATIONS
    citations = [
        {
            "gold_table": "gold_business_service_health",
            "row_key": f"row-{index}",
            "as_of": "2026-09-01T00:00:00Z",
            "confidence": 0.9,
        }
        for index in range(limit + int(over_limit))
    ]
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {
            "content": [{"type": "text", "text": _finding_line(citations=citations)}]
        },
    )
    inventory = _default_provider_context().resolve_provider("inventory_read_port")
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            agent=agent,
            provider_context=_ProviderContext(inventory),
            effective_scope=Scope.unrestricted(),
            metrics=metrics,
        )
    )

    context = agent.calls[0]["context"]
    if over_limit:
        assert context["gold_grounding"] is None
        assert context["gold_grounding_degraded"] == "Gold grounding evidence limit exceeded"
        assert inventory.calls == []
        assert metrics.query_calls[0]["citation_count"] == 0
    else:
        assert context["gold_grounding"]["findings"]
        assert context["gold_grounding_degraded"] is None
        assert len(inventory.calls) == 1


@pytest.mark.parametrize("over_limit", [False, True])
def test_gold_resource_limit_is_enforced_before_delegation(monkeypatch, over_limit: bool) -> None:
    limit = gold_grounding_specialist.MAX_SELECTED_RESOURCES
    resource_ids = {_RESOURCE_ID} | {
        _RESOURCE_ID[:-4] + f"vm-{index}" for index in range(limit - 1 + int(over_limit))
    }
    assert len(resource_ids) == limit + int(over_limit)
    calls = _install_mcp_server(
        monkeypatch,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "result": {"content": [{"type": "text", "text": _finding_line()}]},
        },
    )
    delegation = _Delegation()
    agent = _Agent()
    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(resource_ids=frozenset(resource_ids)),
            agent=agent,
            delegation=delegation,
            effective_scope=Scope.unrestricted(),
        )
    )

    context = agent.calls[0]["context"]
    if over_limit:
        assert context["gold_grounding"] is None
        assert context["gold_grounding_degraded"] == "Gold grounding scope unavailable"
        assert delegation.calls == 0
        assert calls == []
    else:
        assert context["gold_grounding"]["findings"]
        assert delegation.calls == 1
        assert calls.count("tools/call") == 1


def test_partially_malformed_gold_batch_is_not_forwarded(monkeypatch) -> None:
    monkeypatch.setattr("fabric_pipelines.gold_grounding_contract.time.sleep", lambda _seconds: None)
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {"content": [{"type": "text", "text": f"{_finding_line()}\n{{bad"}]},
    )
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": []},
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            effective_scope=Scope.unrestricted(),
        )
    )
    assert agent.calls[0]["context"]["gold_grounding"] is None
    assert agent.calls[0]["context"]["gold_grounding_degraded"] == "unparseable Gold evidence"
    assert metrics.query_calls[0]["citation_count"] == 0
    assert metrics.scope_violation_calls == 0


def test_provider_degraded_reason_is_not_recorded_as_metric_attribute(monkeypatch) -> None:
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {
            "content": [{
                "type": "text",
                "text": _finding_line(
                    degraded=True,
                    degraded_reason="PRIVATE_PROVIDER_DETAIL",
                ),
            }]
        },
    )
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": []},
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            effective_scope=Scope.unrestricted(),
        )
    )
    assert metrics.query_calls[0]["degraded"] is True
    assert metrics.query_calls[0]["degraded_reason"] == "Gold evidence reported degraded"
    assert "PRIVATE_PROVIDER_DETAIL" not in str(metrics.query_calls)
    assert "PRIVATE_PROVIDER_DETAIL" not in str(agent.calls)
    assert agent.calls[0]["context"]["gold_grounding"] is None


def test_unparseable_gold_sentinel_is_not_forwarded_as_a_citation(monkeypatch) -> None:
    monkeypatch.setattr("fabric_pipelines.gold_grounding_contract.time.sleep", lambda _seconds: None)
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {"content": [{"type": "text", "text": "{bad\n{bad\n{bad"}]},
    )
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": []},
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            effective_scope=Scope.unrestricted(),
        )
    )
    assert agent.calls[0]["context"]["gold_grounding"] is None
    assert agent.calls[0]["context"]["gold_grounding_degraded"] == "unparseable Gold evidence"
    assert metrics.query_calls[0]["citation_count"] == 0
    assert metrics.scope_violation_calls == 0


def test_valid_mcp_response_merges_evidence_with_ontology(monkeypatch) -> None:
    calls = _install_mcp_server(
        monkeypatch,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "result": {"content": [{"type": "text", "text": _finding_line()}]},
        },
    )
    agent = _Agent()
    metrics = _Metrics()
    delegation = _Delegation()
    ontology_context = {"findings": [{"summary": "ontology-still-present"}]}

    answer = asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context=ontology_context,
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            delegation=delegation,
            effective_scope=Scope.unrestricted(),
        )
    )

    assert answer.text == "ok"
    call = agent.calls[0]
    merged_context = call["context"]
    assert merged_context["findings"] == ontology_context["findings"]
    assert merged_context["gold_grounding"]["findings"][0]["finding_id"] == "gold-finding-1"
    assert merged_context["gold_grounding_degraded"] is None
    assert "gold_grounding" in call["evidence_refs"]
    assert metrics.query_calls[0]["degraded"] is False
    assert metrics.query_calls[0]["citation_count"] == 1
    assert delegation.calls == 1
    assert calls == [
        "initialize", "notifications/initialized", "tools/list",
        "server/discover", "tools/call", "DELETE",
    ]


@pytest.mark.parametrize(
    ("payload", "degraded_reason"),
    [
        (
            {
                "jsonrpc": "2.0",
                "id": 4,
                "error": {"code": -32603, "message": "PRIVATE_PROVIDER_DETAIL"},
            },
            "Gold-grounding MCP protocol error",
        ),
        (
            {
                "jsonrpc": "2.0",
                "id": 4,
                "error": {
                    "code": -32601,
                    "message": "Internal error CapacityNotActive.Capacity PRIVATE_PROVIDER_DETAIL",
                },
            },
            "Fabric Data Agent capacity is inactive",
        ),
        ([], "Malformed Gold-grounding MCP response"),
        (
            {"jsonrpc": "2.0", "id": 4, "result": {"content": None}},
            "Malformed Gold-grounding MCP response",
        ),
        ({"jsonrpc": "2.0", "id": 4, "result": {"content": []}}, "empty Gold evidence"),
        (
            {
                "jsonrpc": "2.0",
                "id": 4,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": "PRIVATE_PROVIDER_DETAIL"}],
                },
            },
            "Gold-grounding MCP tool error",
        ),
    ],
)
def test_invalid_gold_response_preserves_ontology(monkeypatch, payload, degraded_reason) -> None:
    calls = _install_mcp_server(monkeypatch, payload)
    agent = _Agent()
    metrics = _Metrics()
    ontology_context = {"findings": [{"summary": "ontology-still-present"}]}

    answer = asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context=ontology_context,
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            effective_scope=Scope.unrestricted(),
        )
    )

    assert answer.text == "ok"
    call = agent.calls[0]
    merged_context = call["context"]
    assert merged_context["findings"] == ontology_context["findings"]
    assert merged_context["gold_grounding"] is None
    assert merged_context["gold_grounding_degraded"] == degraded_reason
    assert "PRIVATE_PROVIDER_DETAIL" not in str(merged_context)
    assert "gold_grounding" not in call["evidence_refs"]
    assert metrics.query_calls[0]["degraded"] is True
    assert metrics.query_calls[0]["degraded_reason"] == degraded_reason
    assert metrics.query_calls[0]["citation_count"] == 0
    assert calls.count("tools/call") == 1


@pytest.mark.parametrize(
    "content",
    [[], [{"type": "text", "text": ""}], [{"type": "image", "data": "ignored"}]],
)
def test_empty_gold_output_degrades_without_claiming_success(monkeypatch, content) -> None:
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {"isError": False, "content": content},
    )
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology-still-present"}]},
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            effective_scope=Scope.unrestricted(),
        )
    )

    merged_context = agent.calls[0]["context"]
    assert merged_context["gold_grounding"] is None
    assert merged_context["gold_grounding_degraded"] == "empty Gold evidence"
    assert metrics.query_calls[0]["degraded"] is True
    assert metrics.query_calls[0]["citation_count"] == 0


def test_unparseable_gold_response_degrades_without_claiming_gold_success(monkeypatch) -> None:
    def fake_query_gold_grounding(**_kwargs):
        return {
            "isError": False,
            "content": [{"type": "text", "text": "No structured findings available."}],
        }

    _patch_gold_query(
        monkeypatch,
        fake_query_gold_grounding,
    )
    agent = _Agent()
    metrics = _Metrics()

    asyncio.run(
        answer_with_gold_grounding(
            question="What changed?",
            ontology_context={"findings": [{"summary": "ontology-still-present"}]},
            scope=_Scope(),
            agent=agent,
            metrics=metrics,
            effective_scope=Scope.unrestricted(),
        )
    )

    merged_context = agent.calls[0]["context"]
    assert merged_context["gold_grounding"] is None
    assert merged_context["gold_grounding_degraded"] == "unparseable Gold evidence"
    assert metrics.query_calls[0]["degraded"] is True
    assert metrics.query_calls[0]["citation_count"] == 0


def test_gold_citations_are_ranked_and_truncated_before_ontology_context(monkeypatch) -> None:
    now = datetime(2026, 9, 1, tzinfo=UTC)
    citations: list[dict[str, object]] = []
    for index in range(8):
        citations.append(
            {
                "gold_table": "gold_topology",
                "row_key": f"row-{index}-" + ("x" * 700),
                "as_of": (now - timedelta(hours=index)).isoformat().replace("+00:00", "Z"),
                "confidence": round(1.0 - (index * 0.1), 2),
            }
        )
    # Scramble order so ranking must be applied.
    unsorted = [citations[i] for i in (5, 7, 1, 6, 0, 4, 2, 3)]

    def fake_query_gold_grounding(**_kwargs):
        return {
            "isError": False,
            "content": [{"type": "text", "text": _finding_line(citations=unsorted)}],
        }

    _patch_gold_query(
        monkeypatch,
        fake_query_gold_grounding,
    )
    agent = _Agent()
    ontology_context = {"ontology_payload": "o" * 19_000}

    asyncio.run(
        answer_with_gold_grounding(
            question="What depends on demo-vnet?",
            ontology_context=ontology_context,
            scope=_Scope(),
            agent=agent,
            effective_scope=Scope.unrestricted(),
        )
    )

    merged_context = agent.calls[0]["context"]
    assert merged_context["ontology_payload"] == ontology_context["ontology_payload"]
    kept = merged_context["gold_grounding"]["findings"][0]["citations"]
    assert len(kept) < len(unsorted)
    assert kept[0]["row_key"].startswith("row-0-")
    kept_row_indices = [int(citation["row_key"].split("-")[1]) for citation in kept]
    assert kept_row_indices == sorted(kept_row_indices)


@pytest.mark.parametrize("over_limit", [False, True])
def test_gold_narration_budget_is_enforced_even_with_small_ontology_context(
    monkeypatch, over_limit: bool
) -> None:
    finding = json.loads(_finding_line())
    finding["citations"][0]["row_key"] = "x"
    initial_size = len(json.dumps({"findings": [finding]}, ensure_ascii=False))
    budget = gold_grounding_specialist._GOLD_CONTEXT_BUDGET_CHARS
    finding["citations"][0]["row_key"] = "x" * (budget - initial_size + 1 + int(over_limit))
    assert len(json.dumps({"findings": [finding]}, ensure_ascii=False)) == budget + int(over_limit)
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {"content": [{"type": "text", "text": json.dumps(finding)}]},
    )
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={},
            scope=_Scope(),
            agent=agent,
            effective_scope=Scope.unrestricted(),
            metrics=metrics,
        )
    )

    context = agent.calls[0]["context"]
    if over_limit:
        assert context["gold_grounding"] is None
        assert context["gold_grounding_degraded"] == "Gold grounding narration budget exhausted"
        assert metrics.query_calls[0]["citation_count"] == 0
    else:
        assert len(json.dumps(context["gold_grounding"], ensure_ascii=False)) == budget
        assert context["gold_grounding_degraded"] is None


def test_narration_call_sets_max_output_tokens_800(monkeypatch) -> None:
    def fake_query_gold_grounding(**_kwargs):
        return {"isError": False, "content": [{"type": "text", "text": _finding_line()}]}

    _patch_gold_query(
        monkeypatch,
        fake_query_gold_grounding,
    )
    agent = _Agent()

    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={"findings": []},
            scope=_Scope(),
            agent=agent,
            effective_scope=Scope.unrestricted(),
        )
    )

    assert agent.calls[0]["max_output_tokens"] == 800


def test_inventory_missing_resource_rejects_batch(monkeypatch, collected_inventory_conflicts) -> None:
    def fake_query_gold_grounding(**_kwargs):
        return {"isError": False, "content": [{"type": "text", "text": _finding_line()}]}

    _patch_gold_query(
        monkeypatch,
        fake_query_gold_grounding,
    )
    agent = _Agent()
    inventory = _InventoryPort(mapping={})
    metrics = _Metrics()
    effective_scope = Scope.unrestricted()

    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={"findings": []},
            scope=_Scope(),
            agent=agent,
            provider_context=_ProviderContext(inventory),
            effective_scope=effective_scope,
            metrics=metrics,
        )
    )

    merged_context = agent.calls[0]["context"]
    _assert_inventory_conflict_rejected(agent)
    conflicts = collected_inventory_conflicts
    assert conflicts[0]["reason"] == "resource_not_found"
    assert conflicts[0]["citation"]["row_key"] == "row-1"
    assert "row-1" not in str(merged_context)
    assert metrics.inventory_conflict_calls == 1
    assert metrics.query_calls[0]["degraded_reason"] == "Gold grounding inventory conflicts detected"
    assert inventory.calls and inventory.calls[0][0] == effective_scope


@pytest.mark.parametrize(
    ("returned_id", "lifecycle", "reason"),
    [
        (_RESOURCE_ID[:-4] + "vm-b", "active", "resource_identity_mismatch"),
        ("", "active", "resource_identity_mismatch"),
        ("not-an-arm-id", "active", "resource_identity_mismatch"),
        (_RESOURCE_ID, None, "lifecycle_unverified"),
        (_RESOURCE_ID, "unknown", "lifecycle_unverified"),
        (_RESOURCE_ID, "succeeded", "lifecycle_unverified"),
    ],
)
def test_inventory_must_prove_resource_identity_and_active_lifecycle(
    monkeypatch, collected_inventory_conflicts, returned_id, lifecycle, reason
) -> None:
    _patch_gold_query(
        monkeypatch, lambda **_kwargs: {"content": [{"type": "text", "text": _finding_line()}]}
    )
    inventory = _InventoryPort({
        _RESOURCE_ID: {
            "resource_id": returned_id,
            "subscription_id": "sub-1",
            "resource_group": "rg-1",
            "lifecycle_status": lifecycle,
        }
    })
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={"findings": [{"summary": "ontology"}]},
            scope=_Scope(),
            agent=agent,
            provider_context=_ProviderContext(inventory),
            effective_scope=Scope.unrestricted(),
            metrics=metrics,
        )
    )

    _assert_inventory_conflict_rejected(agent)
    assert collected_inventory_conflicts[0]["reason"] == reason
    assert metrics.inventory_conflict_calls == 1
    assert agent.calls[0]["context"]["findings"] == [{"summary": "ontology"}]


def test_inventory_conflict_notice_survives_bounded_narration_context(monkeypatch) -> None:
    finding_line = _finding_line()
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {"content": [{"type": "text", "text": finding_line}]},
    )
    ontology_context = {
        "payload": "x" * (MAX_CONTEXT_CHARS + 500),
        "gold_grounding_inventory_conflict_notice": "stale notice",
    }
    agent = _Agent()

    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context=ontology_context,
            scope=_Scope(),
            agent=agent,
            provider_context=_ProviderContext(_InventoryPort(mapping={})),
            effective_scope=Scope.unrestricted(),
        )
    )

    context = agent.calls[0]["context"]
    _assert_inventory_conflict_rejected(agent)
    assert len(json.dumps(context)) > MAX_CONTEXT_CHARS
    bounded = json.loads(_serialize_bounded_context(context))
    assert bounded["_truncation"] == "(truncated)"
    assert "Gold evidence was withheld" in bounded[
        "gold_grounding_inventory_conflict_notice"
    ]


def test_inventory_ownership_or_lifecycle_mismatch_rejects_batch(
    monkeypatch, collected_inventory_conflicts
) -> None:
    resource_a = "/subscriptions/sub-1/resourceGroups/rg-1/providers/Microsoft.Compute/virtualMachines/vm-a"
    resource_b = "/subscriptions/sub-1/resourceGroups/rg-1/providers/Microsoft.Compute/virtualMachines/vm-b"

    def fake_query_gold_grounding(**_kwargs):
        return {
            "isError": False,
            "content": [
                {
                    "type": "text",
                    "text": _finding_line(
                        resource_ids=[resource_a, resource_b],
                        citations=[
                            {
                                "gold_table": "ontology_entities",
                                "row_key": resource_a,
                                "as_of": "2026-09-01T00:00:00Z",
                                "confidence": 0.9,
                            },
                            {
                                "gold_table": "ontology_entities",
                                "row_key": resource_b,
                                "as_of": "2026-09-01T00:00:00Z",
                                "confidence": 0.8,
                            },
                        ],
                    ),
                }
            ],
        }

    _patch_gold_query(
        monkeypatch,
        fake_query_gold_grounding,
    )
    agent = _Agent()
    inventory = _InventoryPort(
        mapping={
            resource_a: {
                "resource_id": resource_a,
                "subscription_id": "sub-other",
                "resource_group": "rg-1",
                "lifecycle_status": "active",
            },
            resource_b: {
                "resource_id": resource_b,
                "subscription_id": "sub-1",
                "resource_group": "rg-1",
                "lifecycle_status": "retired",
            },
        }
    )
    metrics = _Metrics()

    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={"findings": []},
            scope=_Scope(resource_ids=frozenset({resource_a, resource_b})),
            agent=agent,
            provider_context=_ProviderContext(inventory),
            effective_scope=Scope.unrestricted(),
            metrics=metrics,
        )
    )

    _assert_inventory_conflict_rejected(agent)
    conflicts = collected_inventory_conflicts
    reasons = {conflict["reason"] for conflict in conflicts}
    assert "subscription_mismatch" in reasons
    assert "lifecycle_mismatch" in reasons
    assert metrics.inventory_conflict_calls == 2


def test_inventory_conflicts_follow_citation_identity_not_list_position(
    monkeypatch, collected_inventory_conflicts
) -> None:
    resource_a = _RESOURCE_ID
    resource_b = resource_a[:-4] + "vm-b"
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {
            "content": [
                {
                    "type": "text",
                    "text": _finding_line(
                        resource_ids=[resource_a, resource_b],
                        citations=[
                            {
                                "gold_table": "operational_context_graph_v2.dbo.ontology_entities",
                                "row_key": resource_b.upper(),
                                "as_of": "2026-09-01T00:00:00Z",
                                "confidence": 0.9,
                            },
                            {
                                "gold_table": "ontology_entities",
                                "row_key": resource_a,
                                "as_of": "2026-09-01T00:00:00Z",
                                "confidence": 0.8,
                            },
                        ],
                    ),
                }
            ]
        },
    )
    inventory = _InventoryPort(
        mapping={
            resource_a: {
                "resource_id": resource_a,
                "subscription_id": "sub-1",
                "resource_group": "rg-1",
                "lifecycle_status": "active",
            },
            resource_b: {
                "resource_id": resource_b,
                "subscription_id": "sub-1",
                "resource_group": "rg-1",
                "lifecycle_status": "retired",
            },
        }
    )
    agent = _Agent()

    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={},
            scope=_Scope(resource_ids=frozenset({resource_a, resource_b})),
            agent=agent,
            provider_context=_ProviderContext(inventory),
            effective_scope=Scope.unrestricted(),
        )
    )

    _assert_inventory_conflict_rejected(agent)
    conflicts = collected_inventory_conflicts
    assert len(conflicts) == 1
    assert conflicts[0]["reason"] == "lifecycle_mismatch"
    assert conflicts[0]["resource_id"] == resource_b
    assert conflicts[0]["citation"]["row_key"] == resource_b.upper()


@pytest.mark.parametrize(
    ("resource_ids", "gold_table", "row_key"),
    [
        (
            [_RESOURCE_ID, _RESOURCE_ID[:-4] + "vm-b"],
            "ontology_relationships",
            "relationship://example",
        ),
        (
            [_RESOURCE_ID, _RESOURCE_ID[:-4] + "vm-b"],
            "ontology_relationships",
            _RESOURCE_ID,
        ),
        (
            [_RESOURCE_ID, _RESOURCE_ID[:-4] + "vm-b"],
            "ontology_relationships",
            _RESOURCE_ID[:-4] + "vm-c",
        ),
        ([_RESOURCE_ID], "ontology_relationships", _RESOURCE_ID[:-4] + "vm-c"),
        ([_RESOURCE_ID], "ontology_entities", "entity://unknown"),
        ([_RESOURCE_ID], "ontology_entities", _RESOURCE_ID[:-4] + "vm-c"),
    ],
)
def test_inventory_conflicts_do_not_guess_unresolved_citation_resources(
    monkeypatch, collected_inventory_conflicts, resource_ids, gold_table, row_key
) -> None:
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {
            "content": [
                {
                    "type": "text",
                    "text": _finding_line(
                        resource_ids=resource_ids,
                        citations=[
                            {
                                "gold_table": gold_table,
                                "row_key": row_key,
                                "as_of": "2026-09-01T00:00:00Z",
                                "confidence": 0.9,
                            }
                        ],
                    ),
                }
            ]
        },
    )
    inventory = _InventoryPort(
        mapping={
            resource_id: {
                "resource_id": resource_id,
                "subscription_id": "sub-1",
                "resource_group": "rg-1",
                "lifecycle_status": "active",
            }
            for resource_id in resource_ids
        }
    )
    agent = _Agent()
    metrics = _Metrics()

    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={},
            scope=_Scope(resource_ids=frozenset(resource_ids)),
            agent=agent,
            provider_context=_ProviderContext(inventory),
            effective_scope=Scope.unrestricted(),
            metrics=metrics,
        )
    )

    _assert_inventory_conflict_rejected(agent)
    conflicts = collected_inventory_conflicts
    assert conflicts == [
        {
            "reason": "citation_resource_unresolved",
            "citation": conflicts[0]["citation"],
            "inventory": None,
        }
    ]
    assert conflicts[0]["citation"]["row_key"] == row_key
    assert {resource_id for _scope, resource_id in inventory.calls} == set(resource_ids)
    assert metrics.inventory_conflict_calls == 1


def test_inventory_checks_unmatched_resources_without_attributing_a_citation(
    monkeypatch, collected_inventory_conflicts
) -> None:
    resource_a = _RESOURCE_ID
    resource_b = resource_a[:-4] + "vm-b"
    _patch_gold_query(
        monkeypatch,
        lambda **_kwargs: {
            "content": [
                {
                    "type": "text",
                    "text": _finding_line(
                        resource_ids=[resource_a, resource_b],
                        citations=[
                            {
                                "gold_table": "ontology_entities",
                                "row_key": resource_a,
                                "as_of": "2026-09-01T00:00:00Z",
                                "confidence": 0.9,
                            }
                        ],
                    ),
                }
            ]
        },
    )
    inventory = _InventoryPort(
        mapping={
            resource_a: {
                "resource_id": resource_a,
                "subscription_id": "sub-1",
                "resource_group": "rg-1",
                "lifecycle_status": "active",
            },
            resource_b: {
                "resource_id": resource_b,
                "subscription_id": "sub-1",
                "resource_group": "rg-1",
                "lifecycle_status": "retired",
            },
        }
    )
    agent = _Agent()

    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={},
            scope=_Scope(resource_ids=frozenset({resource_a, resource_b})),
            agent=agent,
            provider_context=_ProviderContext(inventory),
            effective_scope=Scope.unrestricted(),
        )
    )

    _assert_inventory_conflict_rejected(agent)
    conflicts = collected_inventory_conflicts
    assert len(conflicts) == 1
    assert conflicts[0]["reason"] == "lifecycle_mismatch"
    assert conflicts[0]["resource_id"] == resource_b
    assert conflicts[0]["citation"] is None


def test_inventory_conflicts_remain_correct_after_citation_ranking(monkeypatch) -> None:
    resource_a = _RESOURCE_ID
    resource_b = resource_a[:-4] + "vm-b"
    citations = [
        {
            "gold_table": "ontology_entities",
            "row_key": resource_a,
            "as_of": "2026-09-01T00:00:00Z",
            "confidence": 0.1,
        },
        {
            "gold_table": "ontology_entities",
            "row_key": resource_b,
            "as_of": "2026-09-01T00:00:00Z",
            "confidence": 0.9,
        },
        {
            "gold_table": "ontology_entities",
            "row_key": resource_a,
            "as_of": "2026-09-01T00:00:00Z",
            "confidence": 0.8,
        },
    ]
    finding = json.loads(_finding_line(resource_ids=[resource_a, resource_b], citations=citations))
    expected_finding = {**finding, "citations": [citations[1], citations[2]]}
    expected_context = {
        "gold_grounding": {"findings": [expected_finding]},
        "gold_grounding_degraded": None,
    }
    monkeypatch.setattr(
        gold_grounding_specialist,
        "_MAX_CONTEXT_CHARS",
        len(json.dumps(expected_context, ensure_ascii=False)),
    )
    trimmed = gold_grounding_specialist._truncate_gold_evidence(
        ontology_context={},
        gold_evidence={"findings": [finding]},
        degraded_reason="",
    )
    assert trimmed == {"findings": [expected_finding]}
    inventory = _InventoryPort(
        mapping={
            resource_a: {
                "resource_id": resource_a,
                "subscription_id": "sub-1",
                "resource_group": "rg-1",
                "lifecycle_status": "active",
            },
            resource_b: {
                "resource_id": resource_b,
                "subscription_id": "sub-1",
                "resource_group": "rg-1",
                "lifecycle_status": "retired",
            },
        }
    )
    conflicts = gold_grounding_specialist._collect_inventory_conflicts(
        gold_evidence=trimmed,
        inventory_port=inventory,
        effective_scope=Scope.unrestricted(),
        scope=_Scope(resource_ids=frozenset({resource_a, resource_b})),
        metrics=_Metrics(),
    )
    assert len(conflicts) == 1
    assert conflicts[0]["resource_id"] == resource_b
    assert conflicts[0]["citation"]["row_key"] == resource_b


def test_inventory_checks_entire_batch_before_citation_truncation(monkeypatch) -> None:
    resource_a = _RESOURCE_ID
    resource_b = resource_a[:-4] + "vm-b"
    citations = [
        {
            "gold_table": "ontology_entities",
            "row_key": resource_a,
            "as_of": "2026-09-01T00:00:00Z",
            "confidence": 0.9,
        },
        {
            "gold_table": "ontology_entities",
            "row_key": resource_b,
            "as_of": "2026-09-01T00:00:00Z",
            "confidence": 0.1,
        },
    ]
    finding_line = _finding_line(
        resource_ids=[resource_a, resource_b],
        citations=citations,
        summary="PRIVATE_UNVERIFIED_GOLD",
    )
    finding = json.loads(finding_line)
    one_citation = {**finding, "citations": [finding["citations"][0]]}
    context_limit = len(json.dumps({
        "gold_grounding": {"findings": [one_citation]},
        "gold_grounding_degraded": None,
    }, ensure_ascii=False))
    monkeypatch.setattr(gold_grounding_specialist, "_MAX_CONTEXT_CHARS", context_limit)
    trimmed = gold_grounding_specialist._truncate_gold_evidence(
        ontology_context={},
        gold_evidence={"findings": [finding]},
        degraded_reason="",
    )
    assert trimmed == {"findings": [one_citation]}

    _patch_gold_query(
        monkeypatch, lambda **_kwargs: {"content": [{"type": "text", "text": finding_line}]}
    )
    inventory = _InventoryPort({
        resource_a: {
            "resource_id": resource_a,
            "subscription_id": "sub-1",
            "resource_group": "rg-1",
            "lifecycle_status": "active",
        },
        resource_b: {
            "resource_id": resource_b,
            "subscription_id": "sub-1",
            "resource_group": "rg-1",
            "lifecycle_status": "retired",
        },
    })
    agent = _Agent()
    metrics = _Metrics()
    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={},
            scope=_Scope(resource_ids=frozenset({resource_a, resource_b})),
            agent=agent,
            provider_context=_ProviderContext(inventory),
            effective_scope=Scope.unrestricted(),
            metrics=metrics,
        )
    )

    _assert_inventory_conflict_rejected(agent)
    assert "PRIVATE_UNVERIFIED_GOLD" not in str(agent.calls[0]["context"])
    assert {resource_id for _scope, resource_id in inventory.calls} == {resource_a, resource_b}
    assert metrics.inventory_conflict_calls == 1


def test_inventory_conflict_counter_increments_per_conflicting_citation(
    monkeypatch, collected_inventory_conflicts
) -> None:
    resource = "/subscriptions/sub-1/resourceGroups/rg-1/providers/Microsoft.Compute/virtualMachines/vm-a"

    def fake_query_gold_grounding(**_kwargs):
        return {
            "isError": False,
            "content": [
                {
                    "type": "text",
                    "text": _finding_line(
                        resource_ids=[resource],
                        citations=[
                            {
                                "gold_table": "gold_business_service_health",
                                "row_key": "row-conflict-1",
                                "as_of": "2026-09-01T00:00:00Z",
                                "confidence": 0.9,
                            },
                            {
                                "gold_table": "gold_business_service_health",
                                "row_key": "row-conflict-2",
                                "as_of": "2026-09-01T00:00:00Z",
                                "confidence": 0.8,
                            },
                        ],
                    ),
                }
            ],
        }

    _patch_gold_query(
        monkeypatch,
        fake_query_gold_grounding,
    )
    agent = _Agent()
    inventory = _InventoryPort(mapping={resource: None})
    metrics = _Metrics()

    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={"findings": []},
            scope=_Scope(resource_ids=frozenset({resource})),
            agent=agent,
            provider_context=_ProviderContext(inventory),
            effective_scope=Scope.unrestricted(),
            metrics=metrics,
        )
    )

    assert metrics.inventory_conflict_calls == 2
    _assert_inventory_conflict_rejected(agent)
    assert len(collected_inventory_conflicts) == 2
    assert len(inventory.calls) == 1


def test_inventory_agreement_adds_no_conflict_and_no_counter_increment(monkeypatch) -> None:
    resource = "/subscriptions/sub-1/resourceGroups/rg-1/providers/Microsoft.Compute/virtualMachines/vm-a"

    def fake_query_gold_grounding(**_kwargs):
        return {"isError": False, "content": [{"type": "text", "text": _finding_line(resource_ids=[resource])}]}

    _patch_gold_query(
        monkeypatch,
        fake_query_gold_grounding,
    )
    agent = _Agent()
    inventory = _InventoryPort(
        mapping={
            resource: {
                "resource_id": resource,
                "subscription_id": "sub-1",
                "resource_group": "rg-1",
                "lifecycle_status": "active",
            }
        }
    )
    metrics = _Metrics()

    asyncio.run(
        answer_with_gold_grounding(
            question="Question",
            ontology_context={"findings": []},
            scope=_Scope(resource_ids=frozenset({resource})),
            agent=agent,
            provider_context=_ProviderContext(inventory),
            effective_scope=Scope.unrestricted(),
            metrics=metrics,
        )
    )

    merged_context = agent.calls[0]["context"]
    assert "gold_grounding_inventory_conflicts" not in merged_context
    assert metrics.inventory_conflict_calls == 0
