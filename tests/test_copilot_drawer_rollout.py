from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from test_api_copilot_investigation import HEADERS, _context
from test_api_copilot_unified import _canonical_body, _network_hub_canonical_body

from api.app import create_app
from api.evidence import Evidence
from operations.foundry_agent import (
    AgentAnswer,
    FoundryAgentError,
    FoundryCoordinatorPlanner,
    FoundryCoordinatorSynthesisAgent,
)
from operations.investigation import run_investigation
from operations.orchestration_service import OrchestrationService
from operations.tools import STATUS_OK, ToolResult
from tests.copilot_authorization_fixtures import enable_authorized_canary


class CountingExecutiveAgent:
    def __init__(self) -> None:
        self.calls = 0

    def answer(self, **_kwargs):
        self.calls += 1
        raise FoundryAgentError("offline test provider")


@pytest.mark.parametrize(
    (
        "mode",
        "percentage",
        "canonical_enabled",
        "shadow_validated",
        "execution_path",
    ),
    (
        ("compatibility", None, False, False, "compatibility"),
        ("shadow", None, False, True, "compatibility"),
        ("canary", "10", True, False, "canonical"),
    ),
)
def test_drawer_endpoint_applies_rollout_once_without_duplicate_io(
    tmp_path,
    monkeypatch,
    mode,
    percentage,
    canonical_enabled,
    shadow_validated,
    execution_path,
):
    monkeypatch.setenv("AIOPS_COPILOT_ROLLOUT_MODE", mode)
    monkeypatch.setenv("AIOPS_COPILOT_ROLLBACK_MODE", "compatibility")
    monkeypatch.delenv("AIOPS_AGENT_ORCHESTRATION_MODE", raising=False)
    if percentage is None:
        monkeypatch.delenv("AIOPS_COPILOT_CANARY_PERCENTAGE", raising=False)
    else:
        monkeypatch.setenv("AIOPS_COPILOT_CANARY_PERCENTAGE", percentage)
    if mode == "canary":
        enable_authorized_canary(monkeypatch)

    resource_id = (
        "/subscriptions/sub-a/resourceGroups/rg/providers/"
        "Microsoft.Compute/virtualMachines/vm-1"
    )
    compatibility_tool_calls: list[str] = []
    canonical_tool_calls: list[str] = []
    compatibility_executions = 0
    canonical_executions = 0

    def compatibility_execute(*args, **kwargs):
        nonlocal compatibility_executions
        compatibility_executions += 1
        return run_investigation(*args, **kwargs)

    original_canonical_execute = OrchestrationService.execute

    def canonical_execute(self, *args, **kwargs):
        nonlocal canonical_executions
        canonical_executions += 1
        return original_canonical_execute(self, *args, **kwargs)

    def compatibility_call_tool(name, arguments, *, context, scope, principal=None):
        compatibility_tool_calls.append(name)
        return ToolResult(
            status=STATUS_OK,
            data={"resource_id": resource_id},
            evidence=(
                Evidence(
                    source_engine="test",
                    source_table="compatibility-rollout",
                    resource_id=resource_id,
                    confidence="high",
                ),
            ),
        )

    def canonical_call_tool(name, arguments, *, context, scope, principal=None):
        canonical_tool_calls.append(name)
        return ToolResult(
            status=STATUS_OK,
            data={"resource_id": resource_id},
            evidence=(
                Evidence(
                    source_engine="test",
                    source_table="rollout",
                    resource_id=resource_id,
                    confidence="high",
                ),
            ),
        )

    executive = CountingExecutiveAgent()
    context = _context(tmp_path, executive)
    context.executive_summary_agent_provider = lambda: executive
    monkeypatch.setattr(
        "api.routers.copilot.run_investigation",
        compatibility_execute,
    )
    monkeypatch.setattr(OrchestrationService, "execute", canonical_execute)
    monkeypatch.setattr(
        "operations.investigation.call_tool",
        compatibility_call_tool,
    )
    monkeypatch.setattr("api.routers.copilot.call_tool", canonical_call_tool)
    body = _canonical_body()
    body.pop("hint")
    body["question"] = "Give an executive overview of this resource."
    body["snapshot"] = {
        **body["snapshot"],
        "page_kind": "overview",
        "page_id": "operations-overview",
        "selected_entities": [{"type": "azure", "resource_id": resource_id}],
        "evidence": [],
    }

    response = TestClient(
        create_app(context),
        raise_server_exceptions=False,
    ).post(
        "/api/v1/copilot/investigations?subscription=sub-a",
        headers=HEADERS,
        json=body,
    )

    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["rollout"]["mode"] == mode
    assert result["rollout"]["canonical_enabled"] is canonical_enabled
    assert result["rollout"]["shadow_enabled"] is (mode == "shadow")
    assert result["rollout"]["shadow_validated"] is shadow_validated
    assert result["policy_status"] == (
        "accepted" if canonical_enabled else "fallback"
    )
    if execution_path == "compatibility":
        assert compatibility_tool_calls == result["selected_tools"]
        assert compatibility_tool_calls
        assert canonical_tool_calls == []
        assert compatibility_executions == 1
        assert canonical_executions == 0
    else:
        assert canonical_tool_calls == result["selected_tools"]
        assert canonical_tool_calls
        assert compatibility_tool_calls == []
        assert compatibility_executions == 0
        assert canonical_executions == 1
    assert executive.calls == 1


def test_shadow_reports_deterministic_plan_comparison_without_canonical_io(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("AIOPS_COPILOT_ROLLOUT_MODE", "shadow")
    monkeypatch.setenv("AIOPS_COPILOT_ROLLBACK_MODE", "compatibility")
    compatibility_calls: list[str] = []
    canonical_calls: list[str] = []

    def compatibility_call_tool(name, arguments, *, context, scope, principal=None):
        compatibility_calls.append(name)
        return ToolResult(status=STATUS_OK)

    def canonical_call_tool(name, arguments, *, context, scope, principal=None):
        canonical_calls.append(name)
        return ToolResult(status=STATUS_OK)

    def fail_canonical_path(*_args, **_kwargs):
        raise AssertionError("shadow preview executed a canonical I/O path")

    monkeypatch.setattr(
        "operations.investigation.call_tool",
        compatibility_call_tool,
    )
    monkeypatch.setattr("api.routers.copilot.call_tool", canonical_call_tool)
    monkeypatch.setattr(OrchestrationService, "execute", fail_canonical_path)
    monkeypatch.setattr(
        FoundryCoordinatorPlanner,
        "__call__",
        fail_canonical_path,
    )
    monkeypatch.setattr(
        FoundryCoordinatorSynthesisAgent,
        "answer",
        fail_canonical_path,
    )
    body = _canonical_body()
    body.pop("hint")
    body["question"] = "Give an executive overview of this resource."
    body["snapshot"] = {
        **body["snapshot"],
        "page_kind": "overview",
        "page_id": "operations-overview",
        "selected_entities": [],
        "evidence": [],
    }

    response = TestClient(
        create_app(_context(tmp_path, None)),
        raise_server_exceptions=False,
    ).post(
        "/api/v1/copilot/investigations?subscription=sub-a",
        headers=HEADERS,
        json=body,
    )

    assert response.status_code == 200, response.text
    result = response.json()["data"]
    comparison = result["rollout"]["comparison"]
    assert result["rollout"]["shadow_reason"] == "accepted"
    assert comparison["compatibility"]["plan_outcome"] == "planned"
    assert comparison["compatibility"]["selected_tools"] == compatibility_calls
    assert comparison["canonical"]["policy_status"] == "accepted"
    assert comparison["canonical"]["plan_outcome"] == "planned"
    assert comparison["canonical"]["selected_tools"]
    assert canonical_calls == []
    assert result["rollout"]["canonical_preview_external_io"] == {
        "tool_calls": 0,
        "model_or_narration_calls": 0,
    }
    assert all(
        count == 0
        for count in result["rollout"][
            "canonical_preview_external_io"
        ].values()
    )
    assert comparison["matches"]["plan_outcome"] is True
    assert comparison["matches"]["selected_tools"] is True
    assert comparison["divergent_fields"] == []


def test_drawer_endpoint_honors_invalid_rollback_as_compatibility(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("AIOPS_COPILOT_ROLLOUT_MODE", "compatibility")
    monkeypatch.delenv("AIOPS_COPILOT_CANARY_PERCENTAGE", raising=False)
    monkeypatch.setenv("AIOPS_COPILOT_ROLLBACK_MODE", "canonical")
    body = _canonical_body()
    body.pop("hint")

    response = TestClient(
        create_app(_context(tmp_path, None)),
        raise_server_exceptions=False,
    ).post(
        "/api/v1/copilot/investigations?subscription=sub-a",
        headers=HEADERS,
        json=body,
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["rollout"] == {
        "mode": "compatibility",
        "canonical_enabled": False,
        "shadow_enabled": False,
        "shadow_validated": False,
        "shadow_reason": "",
    }


def test_drawer_deterministic_override_retains_compatibility_without_authority(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("AIOPS_COPILOT_ROLLOUT_MODE", "default")
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", "deterministic")
    body = _canonical_body()
    body.pop("hint")

    response = TestClient(
        create_app(_context(tmp_path, None)),
        raise_server_exceptions=False,
    ).post(
        "/api/v1/copilot/investigations?subscription=sub-a",
        headers=HEADERS,
        json=body,
    )

    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["rollout"]["mode"] == "compatibility"
    assert result["rollout"]["canonical_enabled"] is False
    assert result["mutation_authorized"] is False


def test_shadow_rejects_invalid_hint_before_primary_or_preview_io(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("AIOPS_COPILOT_ROLLOUT_MODE", "shadow")
    monkeypatch.setenv("AIOPS_COPILOT_ROLLBACK_MODE", "compatibility")
    compatibility_calls: list[str] = []
    canonical_calls: list[str] = []

    def compatibility_call_tool(name, arguments, *, context, scope, principal=None):
        compatibility_calls.append(name)
        return ToolResult(status=STATUS_OK)

    def canonical_call_tool(name, arguments, *, context, scope, principal=None):
        canonical_calls.append(name)
        return ToolResult(status=STATUS_OK)

    monkeypatch.setattr(
        "operations.investigation.call_tool",
        compatibility_call_tool,
    )
    monkeypatch.setattr("api.routers.copilot.call_tool", canonical_call_tool)
    body = _canonical_body(
        hint={
            "specialist_id": "remediation",
            "tool": "inventory_resources",
            "arguments": {},
        }
    )

    response = TestClient(
        create_app(_context(tmp_path, None)),
        raise_server_exceptions=False,
    ).post(
        "/api/v1/copilot/investigations?subscription=sub-a",
        headers=HEADERS,
        json=body,
    )

    assert response.status_code == 400, response.text
    assert response.json()["error"]["details"]["reason"] == "page_not_granted"
    assert compatibility_calls == []
    assert canonical_calls == []


def test_second_authenticated_principal_cannot_continue_a_drawer_thread(
    tmp_path,
    monkeypatch,
):
    """Wire-level counterpart of the evaluator's ``scope.cross.principal`` case.

    A second principal that authenticates and holds a valid grant must still
    get a 404 for another principal's thread, so a thread id leaks nothing.
    """
    from test_api_copilot_investigation import TOKEN

    from api.rbac import Grant, Principal

    monkeypatch.setenv("AIOPS_COPILOT_ROLLOUT_MODE", "default")
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", "maf")
    second_token = "second-token-0123456789abcdef01"
    principals = {
        TOKEN: Principal(subject="admin@example.com", grants=(Grant("admin"),)),
        second_token: Principal(
            subject="second@example.com", grants=(Grant("admin"),)
        ),
    }
    client = TestClient(
        create_app(_context(tmp_path, None, principals=principals)),
        raise_server_exceptions=False,
    )
    url = "/api/v1/copilot/investigations?subscription=sub-a"
    body = _canonical_body()
    body.pop("hint")

    first = client.post(url, headers=HEADERS, json=body)
    assert first.status_code == 200, first.text
    data = first.json()["data"]
    assert data["rollout"]["canonical_enabled"] is True
    continued = {
        **body,
        "thread_id": data["thread_id"],
        "expected_thread_revision": data["thread_revision"],
    }

    foreign = client.post(
        url,
        headers={"Authorization": f"Bearer {second_token}"},
        json=continued,
    )
    owner = client.post(url, headers=HEADERS, json=continued)

    assert foreign.status_code == 404, foreign.text
    assert owner.status_code == 200, owner.text


def test_shadow_mode_blocks_coordinator_execution_bypass(tmp_path, monkeypatch):
    """A validated coordinator must not become the live answer during shadow.

    Regression test for a bypass where ``coordinator_enabled`` alone (a live
    Foundry ``operations-copilot`` agent, independent of rollout stage) took
    the real OrchestrationService.execute() branch even when
    rollout.canonical_enabled is False, letting real tool calls/synthesis
    reach the client during shadow instead of the compatibility path.
    """

    monkeypatch.setenv("AIOPS_COPILOT_ROLLOUT_MODE", "shadow")
    monkeypatch.setenv("AIOPS_COPILOT_ROLLBACK_MODE", "compatibility")
    monkeypatch.delenv("AIOPS_AGENT_ORCHESTRATION_MODE", raising=False)
    monkeypatch.delenv("AIOPS_COPILOT_CANARY_PERCENTAGE", raising=False)

    class Coordinator:
        agent_name = "operations-copilot"
        agent_version = "5"

        def __init__(self):
            self.calls = 0

        def answer(self, *, question, context, **_kwargs):
            self.calls += 1
            return AgentAnswer(
                text=json.dumps({
                    "steps": [{
                        "specialist_id": "network",
                        "tool_calls": [{
                            "tool": "firewall_nsg_gaps",
                            "arguments": {"category": "firewall_bypass"},
                            "citation_ids": ["snapshot:coverage"],
                            "mutation": False,
                        }],
                        "depends_on": [],
                    }],
                    "estimated_tokens": 0,
                    "max_wall_seconds": 30,
                    "mutation_intent": False,
                }),
                agent_name=self.agent_name,
                agent_version=self.agent_version,
            )

    coordinator = Coordinator()
    canonical_tool_calls: list[str] = []

    def canonical_call_tool(*_args, **_kwargs):
        canonical_tool_calls.append("firewall_nsg_gaps")
        return ToolResult(
            status=STATUS_OK,
            data={"gaps": [], "rule_findings": []},
            evidence=(
                Evidence(
                    source_engine="network.NetworkIntelligenceService",
                    source_table="ontology_entities",
                    confidence="medium",
                ),
            ),
        )

    monkeypatch.setattr("api.routers.copilot.call_tool", canonical_call_tool)

    body = _network_hub_canonical_body()
    body["question"] = "Show inspection bypass paths."
    body["hint"] = {
        "specialist_id": "network",
        "tool": "firewall_nsg_gaps",
        "arguments": {"category": "firewall_bypass"},
    }
    body["snapshot"]["selected_entities"] = []
    body["snapshot"]["evidence"] = []
    body["snapshot"]["material_claims"] = []
    body["snapshot"]["coverage"] = {
        "visible_count": 0,
        "total_count": 0,
        "complete": True,
    }

    response = TestClient(
        create_app(_context(tmp_path, coordinator)),
        raise_server_exceptions=False,
    ).post(
        "/api/v1/copilot/investigations?subscription=sub-a",
        headers=HEADERS,
        json=body,
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["rollout"]["mode"] == "shadow"
    assert data["rollout"]["canonical_enabled"] is False
    assert data["rollout"]["shadow_enabled"] is True
    # Positive evidence that the retained compatibility path answered, so the
    # negative checks below cannot pass merely because the request returned early.
    assert data["policy_status"] == "fallback"
    assert "compatibility_answer" in (data.get("synthesis") or {})
    # client-visible path; the plan-only preview never calls the tool.
    assert canonical_tool_calls == []
    # The response must not claim coordinator delegation occurred.
    assert "coordinator" not in (data.get("synthesis") or {})
