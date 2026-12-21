from __future__ import annotations

import pytest

from operations.foundry_agent import FoundryAgentError, FoundryPromptAgent


@pytest.mark.parametrize(
    "output_type",
    ["mcp_call", "function_call", "web_search_call", "function_call_output", "mcp_approval_request"],
)
def test_tool_free_response_rejects_tool_activity(monkeypatch, output_type):
    agent = FoundryPromptAgent(project_endpoint="https://example.invalid", agent_name="network")
    monkeypatch.setattr(
        agent,
        "_post",
        lambda *_args, **_kwargs: {
            "output_text": "Partial answer",
            "output": [{"type": output_type}],
        },
    )
    with pytest.raises(FoundryAgentError, match="tool"):
        agent.answer(question="Check Azure.", context={})


@pytest.mark.parametrize(
    "output",
    [
        {"type": "message"},
        ["invalid"],
        [{"call_id": "call-1", "name": "tool", "arguments": "{}"}],
        [{"content": "Partial", "call_id": "call-1"}],
    ],
)
def test_tool_free_response_rejects_malformed_output(monkeypatch, output):
    agent = FoundryPromptAgent(project_endpoint="https://example.invalid", agent_name="network")
    monkeypatch.setattr(
        agent, "_post", lambda *_args, **_kwargs: {"output_text": "Partial", "output": output}
    )
    with pytest.raises(FoundryAgentError, match="output"):
        agent.answer(question="Check Azure.", context={})


def test_tool_free_response_accepts_discovery_and_message(monkeypatch):
    agent = FoundryPromptAgent(project_endpoint="https://example.invalid", agent_name="network")
    monkeypatch.setattr(
        agent,
        "_post",
        lambda *_args, **_kwargs: {
            "output": [
                {"type": "mcp_list_tools", "server_label": "azure-mcp"},
                {"type": "message", "content": [{"type": "output_text", "text": "No call."}]},
            ]
        },
    )
    assert agent.answer(question="Check Azure.", context={}).text == "No call."


def test_tool_free_response_accepts_legacy_untyped_text(monkeypatch):
    agent = FoundryPromptAgent(project_endpoint="https://example.invalid", agent_name="network")
    monkeypatch.setattr(
        agent, "_post", lambda *_args, **_kwargs: {"output": [{"content": [{"text": "Hello"}]}]}
    )
    assert agent.answer(question="Check Azure.", context={}).text == "Hello"
