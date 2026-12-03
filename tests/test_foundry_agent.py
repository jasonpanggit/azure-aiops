import io
import json
import threading
import time
import urllib.error

import pytest

from operations.foundry_agent import (
    MAX_CONTEXT_CHARS,
    SPECIALIST_IDS,
    AgentAnswer,
    FoundryAgentError,
    FoundryPromptAgent,
    MicrosoftAgentFrameworkFoundryAgent,
    _serialize_bounded_context,
    select_foundry_agent_class,
    specialist_catalog,
)


def test_large_executive_context_is_transmitted_as_bounded_valid_json() -> None:
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="executive-agent",
        specialist_id="executive_summary",
    )
    context = {
        "findings": [],
        "retained_evidence": [
            {
                "evidence_id": f"thread:prior:{index}",
                "source": "x" * 2_000,
                "status": "ok",
                "observation_status": "historical",
            }
            for index in range(50)
        ],
    }

    prompt = agent.build_prompt("Summarize.", context)
    serialized = prompt.split("PAGE CONTEXT (JSON):\n", 1)[1]

    transmitted = json.loads(serialized)
    assert len(serialized) <= 24_000
    assert {
        item["evidence_id"] for item in transmitted["retained_evidence"]
    } <= {
        item["evidence_id"] for item in context["retained_evidence"]
    }


def test_oversized_first_fact_retains_summary_and_later_facts() -> None:
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="vulnerability-agent",
        specialist_id="vulnerability",
    )
    context = {
        "facts": [
            {
                "tool": "cve_exposure",
                "status": "ok",
                "data": {
                    "total_count": 8_508,
                    "returned_count": 25,
                    "items": [
                        {"id": index, "detail": "x" * 2_000}
                        for index in range(25)
                    ],
                },
                "warning": "",
            },
            {
                "tool": "inventory_resources",
                "status": "ok",
                "data": {"total": 2},
                "warning": "",
            },
        ]
    }

    prompt = agent.build_prompt("Which servers are vulnerable?", context)
    serialized = prompt.split("PAGE CONTEXT (JSON):\n", 1)[1]
    transmitted = json.loads(serialized)

    assert len(serialized) <= 24_000
    assert [fact["tool"] for fact in transmitted["facts"]] == [
        "cve_exposure",
        "inventory_resources",
    ]
    assert transmitted["facts"][0]["status"] == "ok"
    assert transmitted["facts"][0]["data"]["total_count"] == 8_508
    assert transmitted["facts"][0]["data"]["returned_count"] == 25


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_context_size_boundary_preserves_fact_identity(offset: int) -> None:
    context = {
        "facts": [
            {
                "tool": "cve_exposure",
                "status": "ok",
                "data": {"total_count": 8_508, "detail": ""},
                "warning": "",
            }
        ]
    }
    baseline = len(json.dumps(context, ensure_ascii=False))
    context["facts"][0]["data"]["detail"] = "x" * (
        MAX_CONTEXT_CHARS + offset - baseline
    )
    assert len(json.dumps(context, ensure_ascii=False)) == (
        MAX_CONTEXT_CHARS + offset
    )

    transmitted = json.loads(_serialize_bounded_context(context))

    assert len(json.dumps(transmitted, ensure_ascii=False)) <= MAX_CONTEXT_CHARS
    assert transmitted["facts"][0]["tool"] == "cve_exposure"
    assert transmitted["facts"][0]["data"]["total_count"] == 8_508
    if offset <= 0:
        assert transmitted == context
    else:
        assert transmitted["_truncation"] == "(truncated)"
        assert transmitted["facts"][0]["data"]["detail"].endswith("…(truncated)")


def test_many_list_valued_context_keys_remain_within_prompt_limit() -> None:
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="network-agent",
    )
    context = {f"field-{index}": [] for index in range(4_000)}

    prompt = agent.build_prompt("Summarize.", context)
    serialized = prompt.split("PAGE CONTEXT (JSON):\n", 1)[1]

    assert len(serialized) <= 24_000
    assert json.loads(serialized)["_truncation"] == "(truncated)"


def test_rest_agent_honors_per_call_timeout_override(monkeypatch) -> None:
    captured: dict[str, object] = {}
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="executive-agent",
        timeout_seconds=60,
    )

    def fake_post(path, payload, *, versioned=True, timeout_seconds=None):
        captured["timeout_seconds"] = timeout_seconds
        return {"output_text": "Bounded response", "model": "test"}

    monkeypatch.setattr(agent, "_post", fake_post)

    agent.answer(
        question="Summarize.",
        context={"findings": []},
        timeout_seconds=0.25,
    )

    assert captured["timeout_seconds"] == 0.25


def test_rest_agent_enforces_end_to_end_call_deadline(monkeypatch) -> None:
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="executive-agent",
        timeout_seconds=60,
    )

    def slow_post(path, payload, *, versioned=True, timeout_seconds=None):
        time.sleep(0.25)
        return {"output_text": "Late response", "model": "test"}

    monkeypatch.setattr(agent, "_post", slow_post)
    started = time.monotonic()

    with pytest.raises(FoundryAgentError, match="exceeded its time budget"):
        agent.answer(
            question="Summarize.",
            context={"findings": []},
            timeout_seconds=0.02,
        )

    assert time.monotonic() - started < 0.15


def test_rest_agent_deadline_is_not_reset_by_slow_response_chunks(monkeypatch) -> None:
    class SlowResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def read1(self, size):
            time.sleep(0.01)
            return b" "

    monkeypatch.setattr(
        "operations.foundry_agent.urllib.request.urlopen",
        lambda request, timeout: SlowResponse(),
    )
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="executive-agent",
        timeout_seconds=60,
        max_retries=0,
    )
    monkeypatch.setattr(agent._tokens, "token", lambda: "test-token")
    started = time.monotonic()

    with pytest.raises(FoundryAgentError, match="exceeded its time budget"):
        agent.answer(
            question="Summarize.",
            context={"findings": []},
            timeout_seconds=0.04,
        )

    assert time.monotonic() - started < 0.15


def test_specialist_catalog_has_independent_names_and_versions(monkeypatch) -> None:
    for specialist in SPECIALIST_IDS:
        monkeypatch.setenv(f"FOUNDRY_{specialist.upper()}_AGENT_NAME", f"{specialist}-agent")
        monkeypatch.setenv(f"FOUNDRY_{specialist.upper()}_AGENT_VERSION", "2026.08.1")

    catalog = specialist_catalog()

    assert {entry["id"] for entry in catalog} == set(SPECIALIST_IDS)
    assert all(entry["name"] and entry["version"] for entry in catalog)
    assert len({entry["name"] for entry in catalog}) == len(SPECIALIST_IDS)


def test_maf_foundry_agent_invokes_sdk_agent_with_existing_contract(monkeypatch) -> None:
    class Response:
        text = "demo-vnet is depended on by app-subnet."

    calls = []

    class SdkAgent:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def run(self, prompt):
            calls.append(prompt)
            return Response()

    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "operations-copilot")

    agent = MicrosoftAgentFrameworkFoundryAgent.from_env(agent_factory=SdkAgent)

    assert agent is not None
    answer = agent.answer(
        question="What depends on demo-vnet?",
        context={"findings": [{"summary": "demo-vnet observed"}]},
    )
    assert isinstance(answer, AgentAnswer)
    assert answer.text == "demo-vnet is depended on by app-subnet."
    assert answer.agent_name == "operations-copilot"
    assert answer.model == "microsoft-agent-framework"
    assert "What depends on demo-vnet?" in calls[0]


@pytest.mark.parametrize("timeout_seconds", [None, 1.0])
def test_versioned_rest_agent_uses_consumer_route_and_exact_version(
    monkeypatch, timeout_seconds
) -> None:
    monkeypatch.setenv("AIOPS_AZURE_MCP_URL", "configured")
    captured: list[tuple[str, str | None, dict]] = []
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="network/agent",
        agent_version="provider-version-42",
        max_retries=1,
        sleep=lambda _seconds: None,
    )

    def fake_urlopen(request, timeout):
        captured.append(
            (
                request.full_url,
                request.get_header("X-agent-version-override"),
                json.loads(request.data),
            )
        )
        if len(captured) == 1:
            raise urllib.error.HTTPError(
                request.full_url, 503, "unavailable", None, io.BytesIO(b"temporary")
            )
        return io.BytesIO(
            json.dumps(
                {
                    "output_text": "Pinned response",
                    "model": "test",
                    "agent_reference": {
                        "name": "network/agent",
                        "version": "provider-version-42",
                    },
                }
            ).encode()
        )

    monkeypatch.setattr(agent._tokens, "token", lambda: "test-token")
    monkeypatch.setattr("operations.foundry_agent.urllib.request.urlopen", fake_urlopen)
    answer = agent.answer(
        question="What changed?",
        context={"findings": []},
        timeout_seconds=timeout_seconds,
    )

    assert answer.text == "Pinned response"
    assert len(captured) == 2
    for url, version, payload in captured:
        assert url == (
            "https://example/agents/network%2Fagent/endpoint/protocols/"
            "openai/responses?api-version=v1"
        )
        assert version == "provider-version-42"
        assert "agent_reference" not in payload
        assert payload["tool_choice"] == "none"
        assert payload["store"] is False


def test_executive_rest_agent_verifies_tool_free_definition_before_narrating(monkeypatch) -> None:
    agent_version = "provider-version-42"
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="executive-agent",
        specialist_id="executive_summary",
        agent_version=agent_version,
    )
    captured = {"verified": False}

    def fake_urlopen(request, timeout):
        assert request.get_method() == "GET"
        assert request.full_url == (
            "https://example/agents/executive-agent/versions/"
            "provider-version-42?api-version=v1"
        )
        captured["verified"] = True
        return io.BytesIO(
            json.dumps(
                {
                    "name": agent.agent_name,
                    "version": agent_version,
                    "definition": {"kind": "prompt", "tools": []},
                }
            ).encode()
        )

    def fake_post(path, payload, **kwargs):
        assert captured["verified"]
        captured.update(path=path, payload=payload, options=kwargs)
        return {
            "output_text": "Cited summary",
            "agent_reference": {
                "name": agent.agent_name,
                "version": agent_version,
            },
        }

    monkeypatch.setattr(agent._tokens, "token", lambda: "test-token")
    monkeypatch.setattr("operations.foundry_agent.urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr(agent, "_post", fake_post)
    assert agent.answer(question="Summarize.", context={}).text == "Cited summary"
    assert captured["payload"]["tool_choice"] == "none"
    assert captured["payload"]["store"] is False


@pytest.mark.parametrize(
    "metadata",
    [
        {"name": "other", "version": "2", "definition": {"kind": "prompt", "tools": []}},
        {"name": "executive-agent", "version": "1", "definition": {"kind": "prompt", "tools": []}},
        {"name": "executive-agent", "version": "2", "definition": {"kind": "prompt", "tools": [{"type": "mcp"}]}},
        {"name": "executive-agent", "version": "2", "definition": {"kind": "prompt"}},
        {"name": "executive-agent", "version": "2", "definition": {"kind": "other", "tools": []}},
        {},
    ],
)
def test_executive_rejects_unverified_or_tool_enabled_definition(monkeypatch, metadata) -> None:
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="executive-agent",
        specialist_id="executive_summary",
        agent_version="2",
    )
    monkeypatch.setattr(agent._tokens, "token", lambda: "test-token")
    monkeypatch.setattr(
        "operations.foundry_agent.urllib.request.urlopen",
        lambda *_args, **_kwargs: io.BytesIO(json.dumps(metadata).encode()),
    )
    monkeypatch.setattr(
        agent, "_post", lambda *_args, **_kwargs: pytest.fail("narration must not run")
    )

    with pytest.raises(FoundryAgentError, match="tool-free"):
        agent.answer(question="Summarize.", context={})


def test_unversioned_executive_rejects_narration_before_network_io(monkeypatch) -> None:
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="executive-agent",
        specialist_id="executive_summary",
    )
    monkeypatch.setattr(
        "operations.foundry_agent.urllib.request.urlopen",
        lambda *_args, **_kwargs: pytest.fail("unexpected network request"),
    )

    with pytest.raises(FoundryAgentError, match="tool-free"):
        agent.answer(question="Summarize.", context={})


def test_executive_metadata_access_failure_prevents_narration(monkeypatch) -> None:
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="executive-agent",
        specialist_id="executive_summary",
        agent_version="2",
    )
    monkeypatch.setattr(agent._tokens, "token", lambda: "test-token")

    def deny_metadata(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "denied", None, None)

    monkeypatch.setattr("operations.foundry_agent.urllib.request.urlopen", deny_metadata)
    monkeypatch.setattr(
        agent, "_post", lambda *_args, **_kwargs: pytest.fail("narration must not run")
    )

    with pytest.raises(FoundryAgentError, match="HTTP 403"):
        agent.answer(question="Summarize.", context={})


def test_executive_timeout_during_verification_never_starts_late_narration(monkeypatch) -> None:
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="executive-agent",
        specialist_id="executive_summary",
        agent_version="2",
    )
    release = threading.Event()
    verified = threading.Event()
    posted = threading.Event()

    def slow_verification(*, timeout_seconds):
        assert timeout_seconds is not None
        release.wait(timeout=1)
        verified.set()

    monkeypatch.setattr(agent, "_verify_executive_definition", slow_verification)
    monkeypatch.setattr(agent, "_post", lambda *_args, **_kwargs: posted.set())

    try:
        with pytest.raises(FoundryAgentError, match="time budget"):
            agent.answer(question="Summarize.", context={}, timeout_seconds=0.02)
    finally:
        release.set()
    assert verified.wait(timeout=1)
    assert not posted.wait(timeout=0.05)


def test_executive_maf_agent_rejects_unenforceable_tool_restriction() -> None:
    def unexpected_factory(**_kwargs):
        pytest.fail("the SDK must not run an unrestricted executive agent")

    agent = MicrosoftAgentFrameworkFoundryAgent(
        project_endpoint="https://example",
        agent_name="executive-agent",
        specialist_id="executive_summary",
        agent_factory=unexpected_factory,
    )

    with pytest.raises(FoundryAgentError, match="REST"):
        agent.answer(question="Summarize.", context={})


@pytest.mark.parametrize(
    "reference",
    [None, {"name": "other", "version": "2"}, {"name": "network-agent", "version": "1"}],
)
def test_versioned_rest_agent_rejects_unconfirmed_provider_reference(
    monkeypatch, reference
) -> None:
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="network-agent",
        agent_version="2",
    )
    monkeypatch.setattr(
        agent,
        "_post",
        lambda *_args, **_kwargs: {
            "output_text": "Unconfirmed response",
            "agent_reference": reference,
        },
    )

    with pytest.raises(FoundryAgentError, match="agent reference"):
        agent.answer(question="What changed?", context={})


@pytest.mark.parametrize("output_text", ["", "Partial answer before approval"])
def test_rest_agent_reports_pending_mcp_approval_without_returning_text(
    monkeypatch, output_text
) -> None:
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="inventory-agent",
        agent_version="3",
    )
    monkeypatch.setattr(
        agent,
        "_post",
        lambda *_args, **_kwargs: {
            "agent_reference": {"name": "inventory-agent", "version": "3"},
            "output_text": output_text,
            "output": [{"type": "mcp_approval_request"}],
        },
    )

    with pytest.raises(FoundryAgentError, match="requires MCP tool approval"):
        agent.answer(question="Check inventory.", context={})


@pytest.mark.parametrize("version", ["latest", "@latest", "2\r\nInjected: value"])
def test_versioned_rest_agent_rejects_non_immutable_versions_before_io(
    monkeypatch, version
) -> None:
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="network-agent",
        agent_version=version,
    )
    monkeypatch.setattr(
        agent, "_post", lambda *_args, **_kwargs: pytest.fail("unexpected request")
    )

    with pytest.raises(FoundryAgentError, match="immutable"):
        agent.answer(question="What changed?", context={})


def test_unversioned_rest_agent_retains_project_route(monkeypatch) -> None:
    monkeypatch.setenv("AIOPS_AZURE_MCP_URL", "configured")
    captured: dict[str, object] = {}
    agent = FoundryPromptAgent(project_endpoint="https://example", agent_name="network-agent")

    def fake_post(path, payload, *, versioned=True):
        captured.update(path=path, payload=payload, versioned=versioned)
        return {"output_text": "Legacy response"}

    monkeypatch.setattr(agent, "_post", fake_post)
    assert agent.answer(question="What changed?", context={}).text == "Legacy response"
    assert captured["path"] == "/openai/v1/responses"
    assert captured["versioned"] is False
    assert captured["payload"]["agent_reference"] == {
        "type": "agent_reference",
        "name": "network-agent",
    }
    assert captured["payload"]["tool_choice"] == "none"
    assert captured["payload"]["store"] is False


@pytest.mark.parametrize("output_type", ["mcp_call", "function_call"])
def test_rest_agent_rejects_tool_execution_output(monkeypatch, output_type) -> None:
    monkeypatch.setenv("AIOPS_AZURE_MCP_URL", "configured")
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="network-agent",
        agent_version="2",
    )
    monkeypatch.setattr(
        agent,
        "_post",
        lambda *_args, **_kwargs: {
            "agent_reference": {"name": "network-agent", "version": "2"},
            "output_text": "Untrusted partial answer",
            "output": [{"type": output_type}],
        },
    )

    with pytest.raises(FoundryAgentError, match="tool execution is disabled"):
        agent.answer(question="Check Azure.", context={})


def test_rest_agent_accepts_tool_discovery_without_tool_execution(monkeypatch) -> None:
    monkeypatch.setenv("AIOPS_AZURE_MCP_URL", "configured")
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="inventory-agent",
        agent_version="5",
    )
    monkeypatch.setattr(
        agent,
        "_post",
        lambda *_args, **_kwargs: {
            "agent_reference": {"name": "inventory-agent", "version": "5"},
            "output": [
                {"type": "mcp_list_tools", "server_label": "azure-mcp"},
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "No tool was called."}],
                },
            ],
        },
    )

    assert agent.answer(question="Check Azure.", context={}).text == "No tool was called."


def test_versioned_runtime_uses_rest_path_instead_of_preview_maf(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_NETWORK_AGENT_VERSION", "provider-version-42")

    selected = select_foundry_agent_class("network", prefer_maf=True)

    assert selected is FoundryPromptAgent


def test_unversioned_runtime_may_use_preview_maf(monkeypatch) -> None:
    monkeypatch.delenv("FOUNDRY_NETWORK_AGENT_VERSION", raising=False)

    selected = select_foundry_agent_class("network", prefer_maf=True)

    assert selected is MicrosoftAgentFrameworkFoundryAgent


@pytest.mark.parametrize(
    "name",
    ["AIOPS_AZURE_MCP_URL", "AIOPS_AZURE_MCP_AUDIENCE", "AIOPS_AZURE_MCP_API_CLIENT_ID"],
)
def test_azure_mediation_configuration_forces_tool_free_rest(monkeypatch, name) -> None:
    monkeypatch.setenv(name, "configured")
    assert select_foundry_agent_class("network", prefer_maf=True) is FoundryPromptAgent
    captured = {}
    agent = FoundryPromptAgent(project_endpoint="https://example", agent_name="network")

    def fake_post(_path, payload, **_kwargs):
        captured.update(payload)
        return {"output_text": "Answer"}

    monkeypatch.setattr(agent, "_post", fake_post)
    agent.answer(question="Check Azure.", context={})
    assert captured["tool_choice"] == "none"


def test_legacy_rest_preserves_hosted_tool_behavior(monkeypatch) -> None:
    for name in (
        "AIOPS_AZURE_MCP_URL",
        "AIOPS_AZURE_MCP_AUDIENCE",
        "AIOPS_AZURE_MCP_API_CLIENT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    captured = {}
    agent = FoundryPromptAgent(project_endpoint="https://example", agent_name="network")

    def fake_post(_path, payload, **_kwargs):
        captured.update(payload)
        return {"output_text": "Answer", "output": [{"type": "mcp_call"}]}

    monkeypatch.setattr(agent, "_post", fake_post)
    assert agent.answer(question="Check Azure.", context={}).text == "Answer"
    assert "tool_choice" not in captured
    assert "store" not in captured


def test_maf_agent_refuses_mediated_mode_before_provider_io(monkeypatch) -> None:
    monkeypatch.setenv("AIOPS_AZURE_MCP_URL", "configured")
    agent = MicrosoftAgentFrameworkFoundryAgent(
        project_endpoint="https://example", agent_name="network"
    )
    monkeypatch.setattr(
        agent, "_build_sdk_agent", lambda: pytest.fail("unexpected provider I/O")
    )
    with pytest.raises(FoundryAgentError, match="tool-free REST"):
        agent.answer(question="Check Azure.", context={})


def test_coordinator_shared_version_selects_pinned_rest_adapter(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_AGENT_VERSION", "3")
    monkeypatch.delenv("FOUNDRY_OPERATIONS_COPILOT_AGENT_VERSION", raising=False)
    assert select_foundry_agent_class("operations_copilot", prefer_maf=True) is FoundryPromptAgent


def test_unversioned_executive_runtime_uses_enforceable_rest_client(monkeypatch) -> None:
    monkeypatch.delenv("FOUNDRY_EXECUTIVE_SUMMARY_AGENT_VERSION", raising=False)

    selected = select_foundry_agent_class("executive_summary", prefer_maf=True)

    assert selected is FoundryPromptAgent


def test_version_pinning_required_disables_unversioned_legacy_agent(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_NETWORK_AGENT_NAME", "network-agent")
    monkeypatch.delenv("FOUNDRY_NETWORK_AGENT_VERSION", raising=False)
    monkeypatch.setenv("AIOPS_FOUNDRY_VERSION_PINNING_REQUIRED", "true")

    assert FoundryPromptAgent.from_env("network") is None
    assert MicrosoftAgentFrameworkFoundryAgent.from_env("network") is None


def test_version_pinning_required_accepts_pinned_shared_coordinator(
    monkeypatch,
) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "operations-copilot")
    monkeypatch.setenv("FOUNDRY_AGENT_VERSION", "provider-coordinator-42")
    monkeypatch.setenv("AIOPS_FOUNDRY_VERSION_PINNING_REQUIRED", "true")

    rest = FoundryPromptAgent.from_env()
    maf = MicrosoftAgentFrameworkFoundryAgent.from_env()

    assert rest is not None
    assert maf is not None
    assert rest.agent_version == "provider-coordinator-42"
    assert maf.agent_version == "provider-coordinator-42"


def test_legacy_foundry_configuration_is_a_compatible_network_fallback(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "operations-copilot")
    monkeypatch.delenv("FOUNDRY_NETWORK_AGENT_NAME", raising=False)

    agent = FoundryPromptAgent.from_env("network")

    assert agent is not None
    assert agent.agent_name == "operations-copilot"
    assert agent.specialist_id == "network"


def test_specialist_prompt_never_advertises_acquisition_or_mutation_tools(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_NETWORK_AGENT_NAME", "network-agent")

    agent = FoundryPromptAgent.from_env("network")

    assert agent is not None
    prompt = agent.build_prompt("check topology", {"findings": ["scoped"]})
    assert "delete" not in prompt.casefold()
    assert "acquire" not in prompt.casefold()


def test_specialist_prompt_permits_tool_use_beyond_the_page_context(monkeypatch) -> None:
    """The page context must seed the answer without capping it.

    A restrictive "using only the operational context below" instruction
    stopped the agent calling its own governed MCP tools, so any question
    naming a resource absent from the pre-computed context (for example
    "what depends on demo-vnet?" while the page describes a different VNet)
    degraded into an unrelated findings dump.
    """
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_NETWORK_AGENT_NAME", "network-agent")

    agent = FoundryPromptAgent.from_env("network")

    assert agent is not None
    prompt = agent.build_prompt(
        "What depends on demo-vnet?", {"findings": ["unrelated-vnet"]}
    )
    lowered = prompt.casefold()
    assert "using only the operational context" not in lowered
    assert "call your governed tools" in lowered
    # The question must survive verbatim, and grounding must still be required.
    assert "What depends on demo-vnet?" in prompt
    assert "never speculate" in lowered


def test_mediated_specialist_prompt_uses_only_supplied_evidence(monkeypatch) -> None:
    monkeypatch.setenv("AIOPS_AZURE_MCP_URL", "configured")
    agent = FoundryPromptAgent(
        project_endpoint="https://example",
        agent_name="network-agent",
        specialist_id="network",
    )

    prompt = agent.build_prompt("Check topology.", {"findings": ["scoped"]}).casefold()

    assert "you have no tools" in prompt
    assert "call your governed tools" not in prompt
    assert "governed operations mcp tools: none" in prompt
    assert "never speculate" in prompt


def test_executive_prompt_only_uses_supplied_evidence(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_EXECUTIVE_SUMMARY_AGENT_NAME", "executive-agent")

    agent = FoundryPromptAgent.from_env("executive_summary")

    assert agent is not None
    prompt = agent.build_prompt("Summarize.", {"findings": ["known"]}).casefold()
    assert "use only the supplied operational context and specialist findings" in prompt
    assert "you have no tools" in prompt
    assert "call your governed tools" not in prompt


# Phase 6: Test coverage for 7 new specialist agents


def test_vulnerability_agent_from_env_returns_configured_agent(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_VULNERABILITY_AGENT_NAME", "vulnerability-agent")
    monkeypatch.setenv("FOUNDRY_VULNERABILITY_AGENT_VERSION", "2026.08.1")

    agent = FoundryPromptAgent.from_env("vulnerability")

    assert agent is not None
    assert agent.agent_name == "vulnerability-agent"
    assert agent.specialist_id == "vulnerability"
    assert agent.agent_version == "2026.08.1"


def test_patch_agent_from_env_returns_configured_agent(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_PATCH_AGENT_NAME", "patch-agent")
    monkeypatch.setenv("FOUNDRY_PATCH_AGENT_VERSION", "2026.08.1")

    agent = FoundryPromptAgent.from_env("patch")

    assert agent is not None
    assert agent.agent_name == "patch-agent"
    assert agent.specialist_id == "patch"
    assert agent.agent_version == "2026.08.1"


def test_incident_agent_from_env_returns_configured_agent(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_INCIDENT_AGENT_NAME", "incident-agent")
    monkeypatch.setenv("FOUNDRY_INCIDENT_AGENT_VERSION", "2026.08.1")

    agent = FoundryPromptAgent.from_env("incident")

    assert agent is not None
    assert agent.agent_name == "incident-agent"
    assert agent.specialist_id == "incident"
    assert agent.agent_version == "2026.08.1"


def test_change_agent_from_env_returns_configured_agent(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_CHANGE_AGENT_NAME", "change-agent")
    monkeypatch.setenv("FOUNDRY_CHANGE_AGENT_VERSION", "2026.08.1")

    agent = FoundryPromptAgent.from_env("change")

    assert agent is not None
    assert agent.agent_name == "change-agent"
    assert agent.specialist_id == "change"
    assert agent.agent_version == "2026.08.1"


def test_governance_agent_from_env_returns_configured_agent(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_GOVERNANCE_AGENT_NAME", "governance-agent")
    monkeypatch.setenv("FOUNDRY_GOVERNANCE_AGENT_VERSION", "2026.08.1")

    agent = FoundryPromptAgent.from_env("governance")

    assert agent is not None
    assert agent.agent_name == "governance-agent"
    assert agent.specialist_id == "governance"
    assert agent.agent_version == "2026.08.1"


def test_remediation_agent_from_env_returns_configured_agent(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_REMEDIATION_AGENT_NAME", "remediation-agent")
    monkeypatch.setenv("FOUNDRY_REMEDIATION_AGENT_VERSION", "2026.08.1")

    agent = FoundryPromptAgent.from_env("remediation")

    assert agent is not None
    assert agent.agent_name == "remediation-agent"
    assert agent.specialist_id == "remediation"
    assert agent.agent_version == "2026.08.1"


def test_executive_summary_agent_from_env_returns_configured_agent(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_EXECUTIVE_SUMMARY_AGENT_NAME", "executive-summary-agent")
    monkeypatch.setenv("FOUNDRY_EXECUTIVE_SUMMARY_AGENT_VERSION", "2026.08.1")

    agent = FoundryPromptAgent.from_env("executive_summary")

    assert agent is not None
    assert agent.agent_name == "executive-summary-agent"
    assert agent.specialist_id == "executive_summary"
    assert agent.agent_version == "2026.08.1"


@pytest.mark.parametrize(
    "agent_class", [FoundryPromptAgent, MicrosoftAgentFrameworkFoundryAgent]
)
def test_executive_agent_never_falls_back_to_generic_name(monkeypatch, agent_class) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "generic-copilot")
    monkeypatch.delenv("FOUNDRY_EXECUTIVE_SUMMARY_AGENT_NAME", raising=False)
    monkeypatch.delenv("AIOPS_FOUNDRY_VERSION_PINNING_REQUIRED", raising=False)

    assert agent_class.from_env("executive_summary") is None


def test_unconfigured_specialist_agent_returns_none(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    # Do not set any specialist-specific env vars

    agent = FoundryPromptAgent.from_env("vulnerability")

    assert agent is None


def test_specialist_agent_falls_back_to_legacy_foundry_config(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "legacy-copilot")
    monkeypatch.delenv("FOUNDRY_VULNERABILITY_AGENT_NAME", raising=False)

    agent = FoundryPromptAgent.from_env("vulnerability")

    assert agent is not None
    assert agent.agent_name == "legacy-copilot"
    assert agent.specialist_id == "vulnerability"


def test_all_specialist_agents_have_distinct_ids_and_versions(monkeypatch) -> None:
    endpoint = "https://example"
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", endpoint)
    
    agents = {}
    for specialist in SPECIALIST_IDS:
        monkeypatch.setenv(f"FOUNDRY_{specialist.upper()}_AGENT_NAME", f"{specialist}-agent")
        monkeypatch.setenv(f"FOUNDRY_{specialist.upper()}_AGENT_VERSION", f"2026.08.{SPECIALIST_IDS.index(specialist)}")
        agent = FoundryPromptAgent.from_env(specialist)
        agents[specialist] = agent

    assert len(agents) == len(SPECIALIST_IDS)
    assert all(agents[s] is not None for s in SPECIALIST_IDS)
    
    specialist_ids = [agents[s].specialist_id for s in SPECIALIST_IDS]
    assert specialist_ids == list(SPECIALIST_IDS)
    
    versions = [agents[s].agent_version for s in SPECIALIST_IDS]
    assert len(set(versions)) == len(SPECIALIST_IDS)


def test_specialist_catalog_status_ready_when_all_configured(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    for specialist in SPECIALIST_IDS:
        monkeypatch.setenv(f"FOUNDRY_{specialist.upper()}_AGENT_NAME", f"{specialist}-agent")
        monkeypatch.setenv(f"FOUNDRY_{specialist.upper()}_AGENT_VERSION", "2026.08.1")

    catalog = specialist_catalog()

    assert all(entry["status"] == "ready" for entry in catalog)


def test_specialist_catalog_status_unconfigured_when_missing_env_vars(monkeypatch) -> None:
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    # Only configure network agent; others are unconfigured
    monkeypatch.setenv("FOUNDRY_NETWORK_AGENT_NAME", "network-agent")
    monkeypatch.setenv("FOUNDRY_NETWORK_AGENT_VERSION", "2026.08.1")

    catalog = specialist_catalog()

    network_entry = next(e for e in catalog if e["id"] == "network")
    assert network_entry["status"] == "ready"
    
    other_entries = [e for e in catalog if e["id"] != "network"]
    assert all(e["status"] == "unavailable" for e in other_entries)
