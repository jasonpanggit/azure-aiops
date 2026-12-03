"""HTTP tests for multi-agent autonomous investigation."""

from __future__ import annotations

from typing import ClassVar

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.rbac import Authorizer, Grant, Principal
from api.scope import Scope
from api.telemetry import ApiTelemetry
from onboarding.service import SubscriptionOnboardingService
from operations.autonomous_investigation import (
    _resolve_foundry_agent,
    run_autonomous_investigation,
    run_context_investigation,
)
from operations.foundry_agent import AgentAnswer
from operations.page_context import PageSnapshot

TOKEN = "agents-token-0123456789abcdef"


class _Item:
    def __init__(self, payload):
        self.payload = payload

    def to_dict(self):
        return dict(self.payload)


class _Topology:
    def to_dict(self):
        return {
            "resources": [{"id": "vm-payroll-1", "name": "payroll-vm", "subscription_id": "sub-prod", "business_service": "Payroll", "application": "Payroll API", "environment": "prod"}],
            "relationships": [{"source": "vm-payroll-1", "target": "hub", "relationship_type": "routes_through"}],
        }


class _Analysis:
    topology = _Topology()
    gaps: ClassVar[list[_Item]] = [_Item({"gap_id": "gap-1", "title": "Firewall bypass", "business_service": "Payroll", "subscription_id": "sub-prod"})]
    rule_findings: ClassVar[list[_Item]] = [_Item({"finding_id": "rule-1", "title": "Any-any NSG", "business_service": "Payroll", "subscription_id": "sub-prod"})]

    def summary(self):
        return {"resource_count": 1}


class _Network:
    snapshot = type("Snapshot", (), {"observed_at": "2026-01-01T00:00:00+00:00"})()

    def scoped(self, _scope):
        return self

    def analyze(self):
        return _Analysis()


class _Vulnerability:
    freshness = "2026-01-01T00:00:00+00:00"

    def exposures(self, _scope):
        return [{"cve_id": "CVE-2026-0001", "business_service": "Payroll", "severity": "critical"}]


class _Incidents:
    def report(self):
        return {"generated_at": "2026-01-01T00:00:00+00:00", "incidents": [{"incident": {"incident_id": "inc-1", "title": "Payroll outage"}, "business_service": "Payroll", "subscription_id": "sub-prod"}]}


class _Remediation:
    def identify_opportunities(self):
        return {"generated_at": "2026-01-01T00:00:00+00:00", "opportunities": [{"id": "opp-1", "business_service": "Payroll", "subscription_id": "sub-prod"}]}

    def generate_plans(self):
        return {"generated_at": "2026-01-01T00:00:00+00:00", "plans": [{"plan_id": "plan-1", "title": "Patch payroll VM", "business_service": "Payroll", "subscription_id": "sub-prod"}]}


class _Semantic:
    def get_service_context(self, name, subject_type="BusinessService"):
        return {"freshness": "2026-01-01T00:00:00+00:00", "subject": {"name": name, "business_service": name}, "sections": {"ownership": [{"owner": "Finance Ops"}]}}

    def get_application_context(self, name):
        return {"freshness": "2026-01-01T00:00:00+00:00", "subject": {"name": name, "application": name}, "sections": {}}

    def get_risk_context(self, subject):
        return {"freshness": "2026-01-01T00:00:00+00:00", "subject": {"name": subject, "business_service": subject}, "risk": {"score": 80}}

    def search(self, query):
        return {"freshness": "2026-01-01T00:00:00+00:00", "items": [{"name": query, "business_service": "Payroll"}]}


def _client(tmp_path) -> TestClient:
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
        authenticator=StaticTokenAuthenticator(
            {TOKEN: Principal(subject="operator@example.com", grants=(Grant("admin"),))}
        ),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
        semantic_provider=lambda: _Semantic(),
        network_provider=lambda: _Network(),
        vulnerability_provider=lambda: _Vulnerability(),
        hybrid_incident_provider=lambda _subs: _Incidents(),
        remediation_provider=lambda: _Remediation(),
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def test_catalog_lists_specialized_agents(tmp_path):
    response = _client(tmp_path).get("/api/v1/agents/catalog", headers=_auth())

    assert response.status_code == 200
    agent_ids = {agent["id"] for agent in response.json()["data"]["agents"]}
    assert {"network", "vulnerability", "patch", "incident", "change", "governance", "remediation", "executive_summary"} <= agent_ids


def test_investigation_builds_auditable_ledger_and_evaluation(tmp_path):
    response = _client(tmp_path).post(
        "/api/v1/agents/investigations?subscription=sub-prod",
        headers=_auth(),
        json={"objective": 'Investigate "Payroll" incident network CVE patch remediation owner', "timeout_seconds": 5},
    )

    assert response.status_code == 200
    ledger = response.json()["data"]
    assert ledger["ledger_id"].startswith("mai-")
    assert ledger["selected_agents"]
    assert ledger["agent_runs"]
    assert ledger["reconciliation"]["evidence_count"] > 0
    assert ledger["synthesis"]["recommended_plan"]
    assert ledger["evaluation"]["groundedness"] > 0
    assert all(run["hidden_reasoning_exposed"] is False for run in ledger["agent_runs"])


def test_bound_ledger_does_not_expose_binding_or_allow_unverified_history(
    tmp_path, monkeypatch
):
    from operations.autonomous_investigation import InvestigationLedgerStore

    store = InvestigationLedgerStore()
    ledger = {
        "ledger_id": "mai-123456789abc",
        "created_by": "operator@example.com",
        "delegated_user_sha256": "a" * 64,
        "scope": {"subscription": ["sub-prod"]},
        "decisions": [],
        "approvals": [],
        "snapshot": {},
    }
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", "deterministic")
    monkeypatch.setattr("api.routers.multi_agent.ledger_store", lambda: store)
    monkeypatch.setattr("api.routers.mcp.ledger_store", lambda: store)
    monkeypatch.setattr(
        "api.routers.multi_agent.run_autonomous_investigation",
        lambda *_args, **_kwargs: ledger,
    )
    client = _client(tmp_path)
    created = client.post(
        "/api/v1/agents/investigations?subscription=sub-prod",
        headers=_auth(),
        json={"objective": "Investigate test resource", "timeout_seconds": 5},
    )
    assert created.status_code == 200
    assert "delegated_user_sha256" not in created.json()["data"]
    assert "delegated_identity_version" not in created.json()["data"]
    assert store.get(
        ledger["ledger_id"], ledger["created_by"], delegated_user_sha256="a" * 64
    ) is not None

    assert client.get(
        f"/api/v1/agents/investigations/{ledger['ledger_id']}?subscription=sub-prod",
        headers=_auth(),
    ).status_code == 404
    assert client.post(
        f"/api/v1/agents/investigations/{ledger['ledger_id']}/actions?subscription=sub-prod",
        headers=_auth(),
        json={"action": "accept_finding", "payload": {}},
    ).status_code == 404
    assert client.get(
        f"/api/v1/mcp/snapshots/{ledger['ledger_id']}/replay?subscription=sub-prod",
        headers=_auth(),
    ).status_code == 404


@pytest.mark.parametrize("mode", ["canonical", "deterministic"])
def test_data_agent_unavailable_warning_is_preserved_in_ledger(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", mode)
    monkeypatch.setenv("AIOPS_ENABLE_DATA_AGENT_GROUNDING", "true")
    client = _client(tmp_path)
    response = client.post(
        "/api/v1/agents/investigations?subscription=sub-prod",
        headers=_auth(),
        json={"objective": 'Investigate "Payroll" network', "timeout_seconds": 5},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert sum("admission and audit" in item for item in data["warnings"]) == 1
    assert sum("admission and audit" in item for item in response.json()["warnings"]) == 1
    monkeypatch.setenv("AIOPS_ENABLE_DATA_AGENT_GROUNDING", "false")
    persisted = client.get(
        f"/api/v1/agents/investigations/{data['ledger_id']}?subscription=sub-prod",
        headers=_auth(),
    )
    assert persisted.status_code == 200
    assert sum(
        "admission and audit" in item for item in persisted.json()["data"]["warnings"]
    ) == 1
    if mode == "canonical":
        from operations.investigation_thread_store import investigation_thread_store

        turns = investigation_thread_store().history(
            data["thread_id"],
            "operator@example.com",
            Scope({"subscription": ["sub-prod"]}),
        )
        assert sum("admission and audit" in item for item in turns[0]["uncertainty"]) == 1


def test_human_controls_update_principal_scoped_ledger(tmp_path):
    client = _client(tmp_path)
    ledger = client.post(
        "/api/v1/agents/investigations?subscription=sub-prod",
        headers=_auth(),
        json={"objective": 'Investigate "Payroll" remediation', "timeout_seconds": 5},
    ).json()["data"]

    updated = client.post(
        f"/api/v1/agents/investigations/{ledger['ledger_id']}/actions?subscription=sub-prod",
        headers=_auth(),
        json={"action": "assign_owner", "payload": {"owner": "Finance Ops"}},
    )

    assert updated.status_code == 200
    data = updated.json()["data"]
    assert data["status"] == "human_review_in_progress"
    assert data["decisions"][-1]["action"] == "assign_owner"

    reloaded = client.get(
        f"/api/v1/agents/investigations/{ledger['ledger_id']}?subscription=sub-prod",
        headers=_auth(),
    ).json()["data"]
    assert reloaded["decisions"][-1]["payload"]["owner"] == "Finance Ops"


def test_findings_name_subjects_and_severity_not_only_counts(tmp_path):
    """Findings must state what was observed, not just how many rows returned."""
    response = _client(tmp_path).post(
        "/api/v1/agents/investigations?subscription=sub-prod",
        headers=_auth(),
        json={"objective": 'Investigate "Payroll" CVE exposure', "timeout_seconds": 5},
    )

    assert response.status_code == 200
    ledger = response.json()["data"]
    summaries = [
        finding["summary"]
        for run in ledger["agent_runs"]
        for finding in run["findings"]
    ]
    assert summaries
    # The old implementation emitted only "<tool> returned N scoped records".
    assert not any("returned 1 scoped records" in text for text in summaries)
    assert any("CVE-2026-0001" in text for text in summaries), summaries


def test_recommended_plan_is_derived_from_observed_evidence(tmp_path):
    response = _client(tmp_path).post(
        "/api/v1/agents/investigations?subscription=sub-prod",
        headers=_auth(),
        json={"objective": 'Investigate "Payroll" CVE exposure and remediation', "timeout_seconds": 5},
    )

    plan = response.json()["data"]["synthesis"]["recommended_plan"]
    assert plan.startswith("1. ")
    assert "owner" in plan.casefold()


def test_synthesis_degrades_without_foundry_agent(tmp_path):
    """No configured narration agent must still yield a complete synthesis."""
    ledger = _client(tmp_path).post(
        "/api/v1/agents/investigations?subscription=sub-prod",
        headers=_auth(),
        json={"objective": 'Investigate "Payroll" CVE exposure', "timeout_seconds": 5},
    ).json()["data"]

    synthesis = ledger["synthesis"]
    assert synthesis["summary"]
    assert synthesis["recommended_plan"]
    assert synthesis["narration"] == ""
    assert ledger["evaluation"]["cost"]["llm_calls"] == 0


@pytest.mark.parametrize("executive_available", [True, False])
def test_autonomous_synthesis_never_uses_generic_narrator(tmp_path, executive_available):
    class Agent:
        def __init__(self, name):
            self.name = name
            self.calls = 0

        def answer(self, **_kwargs):
            self.calls += 1
            return AgentAnswer(text="Scoped synthesis.", agent_name=self.name)

    executive = Agent("executive")
    generic = Agent("generic")
    context = _client(tmp_path).app.state.context
    context.executive_summary_agent_provider = (
        (lambda: executive) if executive_available else None
    )
    context.foundry_agent_provider = lambda: generic

    ledger = run_autonomous_investigation(
        'Investigate "Payroll" CVE exposure',
        context=context,
        scope=Scope.from_mapping({"subscription": ["sub-prod"]}),
        principal=Principal(subject="operator@example.com", grants=(Grant("admin"),)),
    )

    assert generic.calls == 0
    assert executive.calls == int(executive_available)
    assert ledger["synthesis"]["narration"] == (
        "Scoped synthesis." if executive_available else ""
    )
    if not executive_available:
        assert ledger["synthesis"]["narration_warning"]


def test_page_context_resolves_the_requested_specialist_before_generic_narrator():
    specialist = object()
    generic = object()

    class Context:
        def specialist_agent(self, agent_id):
            assert agent_id == "vulnerability"
            return specialist

        def foundry_agent(self):
            return generic

    assert _resolve_foundry_agent(Context(), "vulnerability") is specialist


def test_network_page_loads_its_own_agent_not_the_legacy_narrator(monkeypatch):
    """The network page must answer as its own specialist.

    ``FOUNDRY_NETWORK_AGENT_NAME`` has to win over the legacy shared
    ``FOUNDRY_AGENT_NAME`` narrator whenever both are configured, which is
    exactly the deployed state.
    """
    from api import runtime

    monkeypatch.setattr(runtime, "_foundry_specialist_agents", {})
    monkeypatch.setenv("AIOPS_AZURE_MCP_URL", "configured")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "operations-copilot")
    monkeypatch.setenv("FOUNDRY_NETWORK_AGENT_NAME", "aiops-network-agent")
    # Resolution must not require a live Foundry data plane.
    monkeypatch.setattr(
        runtime.FoundryPromptAgent, "validate_access", lambda self: None
    )

    agent = runtime._load_foundry_specialist_agent("network")

    assert agent is not None
    assert agent.agent_name == "aiops-network-agent"
    assert agent.specialist_id == "network"


def test_operations_copilot_loader_uses_generic_agent_not_network(monkeypatch):
    """The MAF orchestrator must be Operations Copilot, not a page specialist."""
    from api import runtime

    monkeypatch.setattr(runtime, "_foundry_agent", runtime._UNSET)
    monkeypatch.setenv("AIOPS_AZURE_MCP_URL", "configured")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "operations-copilot")
    monkeypatch.setenv("FOUNDRY_NETWORK_AGENT_NAME", "aiops-network-agent")
    monkeypatch.setattr(
        runtime.FoundryPromptAgent, "validate_access", lambda self: None
    )

    agent = runtime._load_foundry_agent()

    assert agent is not None
    assert agent.agent_name == "operations-copilot"
    assert agent.specialist_id == "operations_copilot"


def test_maf_mode_keeps_foundry_narration_on_tool_free_rest_adapter(monkeypatch):
    """Hosted specialist tools cannot bypass the API's scope-bound executor."""
    from api import runtime

    monkeypatch.setattr(runtime, "_foundry_agent", runtime._UNSET)
    monkeypatch.setenv("AIOPS_AZURE_MCP_URL", "configured")
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", "maf")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "operations-copilot")
    monkeypatch.setattr(runtime.FoundryPromptAgent, "validate_access", lambda self: None)

    agent = runtime._load_foundry_agent()

    assert agent is not None
    assert isinstance(agent, runtime.FoundryPromptAgent)
    assert agent.agent_name == "operations-copilot"
    assert agent.specialist_id == "operations_copilot"


def test_unmediated_legacy_maf_mode_keeps_hosted_tools(monkeypatch):
    from api import runtime

    monkeypatch.setattr(runtime, "_foundry_agent", runtime._UNSET)
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", "maf")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "operations-copilot")
    for name in (
        "AIOPS_AZURE_MCP_URL",
        "AIOPS_AZURE_MCP_AUDIENCE",
        "AIOPS_AZURE_MCP_API_CLIENT_ID",
        "FOUNDRY_AGENT_VERSION",
        "FOUNDRY_OPERATIONS_COPILOT_AGENT_VERSION",
        "AIOPS_FOUNDRY_VERSION_PINNING_REQUIRED",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        runtime.MicrosoftAgentFrameworkFoundryAgent,
        "validate_access",
        lambda self: None,
    )

    agent = runtime._load_foundry_agent()
    assert isinstance(agent, runtime.MicrosoftAgentFrameworkFoundryAgent)


def test_deterministic_rollback_uses_rest_foundry_adapter(monkeypatch):
    """The legacy REST adapter remains available as an explicit rollback path."""
    from api import runtime

    created = []

    class RestAgent:
        def __init__(self, **kwargs):
            self.agent_name = kwargs["agent_name"]
            self.specialist_id = kwargs["specialist_id"]

        @classmethod
        def from_env(cls, specialist_id=None):
            created.append(specialist_id)
            return cls(
                agent_name="operations-copilot",
                specialist_id=specialist_id or "operations_copilot",
            )

        def validate_access(self):
            return None

    monkeypatch.setattr(runtime, "_foundry_agent", runtime._UNSET)
    monkeypatch.setattr(runtime, "FoundryPromptAgent", RestAgent)
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", "deterministic")

    agent = runtime._load_foundry_agent()

    assert agent is not None
    assert created == ["operations_copilot"]
    assert agent.agent_name == "operations-copilot"
    assert agent.specialist_id == "operations_copilot"


def test_specialist_without_its_own_agent_falls_back_to_the_narrator(monkeypatch):
    """The narrator remains a fallback, but only when nothing better exists."""
    from api import runtime

    narrator = object()
    monkeypatch.setattr(runtime, "_foundry_specialist_agents", {})
    monkeypatch.delenv("FOUNDRY_PATCH_AGENT_NAME", raising=False)
    monkeypatch.delenv("FOUNDRY_AGENT_NAME", raising=False)
    monkeypatch.setattr(runtime, "_load_foundry_agent", lambda: narrator)

    assert runtime._load_foundry_specialist_agent("patch") is narrator


@pytest.mark.parametrize("pinning_required", ["true", "false"])
def test_executive_without_its_own_agent_never_falls_back(monkeypatch, pinning_required):
    from api import runtime

    narrator = object()
    monkeypatch.setattr(runtime, "_foundry_specialist_agents", {})
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "generic-copilot")
    monkeypatch.setenv("AIOPS_FOUNDRY_VERSION_PINNING_REQUIRED", pinning_required)
    monkeypatch.delenv("FOUNDRY_EXECUTIVE_SUMMARY_AGENT_NAME", raising=False)
    monkeypatch.setattr(runtime, "_load_foundry_agent", lambda: narrator)

    assert runtime._load_foundry_specialist_agent("executive_summary") is None


def test_api_context_resolves_network_specialist_without_generic_fallback(tmp_path):
    specialist = object()
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
        authenticator=StaticTokenAuthenticator(
            {TOKEN: Principal(subject="operator@example.com", grants=(Grant("admin"),))}
        ),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
        network_agent_provider=lambda: specialist,
    )

    assert context.specialist_agent("network") is specialist


def test_contextual_network_specialist_answers_question_instead_of_emitting_findings(tmp_path):
    class NetworkAgent:
        def answer(self, *, question, context):
            assert question == "Can UAT reach PROD?"
            assert context["page_kind"] == "network"
            return AgentAnswer(
                text="The available evidence does not establish UAT-to-PROD reachability.",
                agent_name="aiops-network-agent",
            )

        def answer_findings(self, **_kwargs):
            raise AssertionError("contextual chat must request a direct answer")

    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
        authenticator=StaticTokenAuthenticator(
            {TOKEN: Principal(subject="operator@example.com", grants=(Grant("admin"),))}
        ),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
        network_provider=lambda: _Network(),
        network_agent_provider=lambda: NetworkAgent(),
    )
    page = PageSnapshot.model_validate({
        "page_kind": "network",
        "page_id": "network-topology",
        "question": "Can UAT reach PROD?",
        "scope": {"declared": {"subscription": ["sub-prod"]}},
        "evidence": [{
            "evidence_id": "network:visible:0",
            "section": "network",
            "data": {"check": "topology", "compliant": True},
        }],
    })

    ledger = run_context_investigation(
        page,
        context=context,
        scope=Scope.from_mapping({"subscription": ["sub-prod"]}),
        principal=Principal(subject="operator@example.com", grants=(Grant("admin"),)),
    )

    assert ledger["synthesis"]["mode"] == "foundry"
    assert ledger["synthesis"]["narration"].startswith("The available evidence")
