from __future__ import annotations

import pytest

from operations.autonomous_investigation import _synthesis
from operations.foundry_agent import (
    FoundryAgentError,
    FoundryPromptAgent,
    MicrosoftAgentFrameworkFoundryAgent,
    select_foundry_agent_class,
)


@pytest.mark.parametrize(
    "setting",
    [
        "AIOPS_AZURE_MCP_URL",
        "AIOPS_AZURE_MCP_AUDIENCE",
        "AIOPS_AZURE_MCP_API_CLIENT_ID",
    ],
)
def test_mediation_selects_tool_free_rest(setting, monkeypatch):
    for name in (
        "AIOPS_AZURE_MCP_URL",
        "AIOPS_AZURE_MCP_AUDIENCE",
        "AIOPS_AZURE_MCP_API_CLIENT_ID",
        "FOUNDRY_NETWORK_AGENT_VERSION",
        "FOUNDRY_USE_AGENT_ENDPOINTS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(setting, "configured")
    assert select_foundry_agent_class("network", prefer_maf=True) is FoundryPromptAgent


@pytest.mark.parametrize(
    "setting",
    [
        "AIOPS_AZURE_MCP_URL",
        "AIOPS_AZURE_MCP_AUDIENCE",
        "AIOPS_AZURE_MCP_API_CLIENT_ID",
    ],
)
def test_mediation_blocks_direct_maf_before_provider_io(setting, monkeypatch):
    monkeypatch.setenv(setting, "configured")
    agent = MicrosoftAgentFrameworkFoundryAgent(
        project_endpoint="https://example.invalid", agent_name="network"
    )
    monkeypatch.setattr(
        agent, "_build_sdk_agent", lambda: pytest.fail("unexpected provider I/O")
    )
    with pytest.raises(FoundryAgentError) as error:
        agent.answer(question="Check Azure.", context={})
    assert "Mediated Azure retrieval requires the tool-free REST client" in str(
        error.value.__cause__
    )


def test_maf_rejects_direct_executive_synthesis(monkeypatch):
    agent = MicrosoftAgentFrameworkFoundryAgent(
        project_endpoint="https://example.invalid",
        agent_name="executive",
        specialist_id="executive_summary",
    )
    monkeypatch.setattr(
        agent, "_build_sdk_agent", lambda: pytest.fail("unexpected provider I/O")
    )
    with pytest.raises(FoundryAgentError) as error:
        agent.answer(question="Summarize.", context={})
    assert "Executive synthesis requires the REST client" in str(error.value.__cause__)


def test_legacy_synthesis_skips_generic_maf_with_hosted_tools(monkeypatch):
    for name in (
        "AIOPS_AZURE_MCP_URL",
        "AIOPS_AZURE_MCP_AUDIENCE",
        "AIOPS_AZURE_MCP_API_CLIENT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    agent = MicrosoftAgentFrameworkFoundryAgent(
        project_endpoint="https://example.invalid",
        agent_name="operations",
        specialist_id="operations_copilot",
    )
    monkeypatch.setattr(
        agent, "_build_sdk_agent", lambda: pytest.fail("unexpected provider I/O")
    )

    synthesis = _synthesis(
        "Investigate",
        [],
        {"reconciled_confidence": 0.0, "missing_providers": []},
        foundry_agent=agent,
    )

    assert synthesis["llm_calls"] == 0
    assert synthesis["narration"] == ""
    assert synthesis["narration_warning"] == (
        "Foundry narration unavailable; deterministic findings returned"
    )
