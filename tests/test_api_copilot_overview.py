"""Authorized, durable Operations overview investigations."""

import io
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from test_api_copilot_investigation import HEADERS, TOKEN, _context

from api.app import create_app
from api.delegated_identity import DelegatedFabricUserIdentity
from api.dependencies import get_delegated_user
from api.rbac import Grant, Principal
from api.routers import copilot
from api.scope import Scope
from intelligence.vulnerability.models import VulnerabilityFinding
from intelligence.vulnerability.service import VulnerabilityIntelligenceService
from network.models import NetworkSnapshot, VNet
from network.service import NetworkIntelligenceService
from operations.copilot_request_store import RECEIPT_TTL_SECONDS, CopilotRequestStore
from operations.foundry_agent import AgentAnswer, FoundryPromptAgent
from operations.investigation_thread_store import (
    InvestigationThreadStore,
    ThreadRevisionConflict,
)
from situations.store import SituationReadProvider
from storage.onelake_documents import OneLakeDocumentStore

PATH = "/api/v1/copilot/investigations"
PARAMS = {"subscription": "sub-a"}
OTHER_TOKEN = "other-token-0123456789abcdef01"


def _key():
    return f"req-{int(time.time() * 1000)}-{uuid.uuid4().hex}"


def _body(**overrides):
    return {
        "question": "What needs attention?",
        "requested_scope": {"subscription": ["sub-a"]},
        "request_key": _key(),
        "snapshot": {
            "version": "2",
            "page_kind": "resource",
            "page_id": "operations-overview",
            "coverage": {"visible_count": 1, "total_count": 1, "complete": True},
            "evidence": [{
                "evidence_id": "browser-fabrication",
                "source": "fabricated-source",
                "data": {"title": "FORGED-BROWSER-FACT", "gap_count": 999999},
            }],
            "material_claims": [{
                "claim_id": "browser-claim",
                "evidence_refs": ["browser-fabrication"],
            }],
        },
        **overrides,
    }


def _assert_rejected_before_admission(response, request_key):
    details = response.json()["error"]["details"]
    assert details["admission_status"] == "rejected_before_admission"
    assert details["request_key"] == request_key


def _assert_no_rejection_signal(response):
    details = response.json()["error"].get("details", {})
    assert details.get("admission_status") != "rejected_before_admission"


@pytest.fixture
def overview(tmp_path, monkeypatch):
    documents = OneLakeDocumentStore(tmp_path / "documents")
    store = InvestigationThreadStore(documents=documents)
    monkeypatch.setattr(copilot, "investigation_thread_store", lambda: store)
    principals = {
        TOKEN: Principal(subject="admin@example.com", grants=(Grant("admin"),)),
        OTHER_TOKEN: Principal(
            subject="reader@example.com",
            grants=(Grant("reader", Scope.from_mapping({"subscription": ["sub-a"]})),),
        ),
    }
    context = _context(tmp_path, None, principals=principals)
    situation_provider = SituationReadProvider(
        None,
        situations=[
            {
                "situation_id": "visible",
                "priority": "P1",
                "subscription": "sub-a",
                "title": "visible situation",
                "affected_resource_ids": ["/subscriptions/sub-b/private-resource"],
            },
            {"situation_id": "hidden", "priority": "P1", "subscription": "sub-b"},
        ],
    )
    network_service = NetworkIntelligenceService(
        NetworkSnapshot(vnets=(
            VNet(resource_id="/subscriptions/sub-a/a", name="a", subscription_id="sub-a"),
            VNet(resource_id="/subscriptions/sub-b/b", name="b", subscription_id="sub-b"),
        )),
    )
    vulnerability_service = VulnerabilityIntelligenceService(findings=(
        VulnerabilityFinding(
            finding_id="one",
            cve_id="CVE-1",
            server_id="a",
            missing_kb="KB1",
            subscription_id="sub-a",
            severity="Critical",
        ),
        VulnerabilityFinding(
            finding_id="two",
            cve_id="CVE-2",
            server_id="b",
            missing_kb="KB2",
            subscription_id="sub-b",
            severity="Critical",
        ),
    ))
    context.situation_provider = Mock(return_value=situation_provider)
    context.network_provider = Mock(return_value=network_service)
    context.vulnerability_provider = Mock(return_value=vulnerability_service)
    context.onboarding = Mock()
    context.onboarding.list.return_value = [
        {
            "connection_id": "a",
            "subscription_id": "sub-a",
            "health_status": "stale",
            "sync_status": "succeeded",
        },
        {
            "connection_id": "b",
            "subscription_id": "sub-b",
            "health_status": "stale",
            "sync_status": "failed",
        },
    ]
    client = TestClient(create_app(context), raise_server_exceptions=False)
    return client, store, documents, context


def test_rebuilds_scoped_evidence_and_recovers_exact_result(overview):
    client, _, _, _ = overview
    body = _body()
    response = client.post(PATH, json=body, params=PARAMS, headers=HEADERS)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["request_key"] == body["request_key"]
    assert data["thread_revision"] == 1
    by_tool = {item["tool"]: item for item in data["tool_results"]}
    assert by_tool["overview_situations"]["data"]["loaded_count"] == 1
    assert by_tool["overview_situations"]["data"]["loaded_p1_count"] == 1
    assert by_tool["overview_vulnerabilities"]["data"]["cve_count"] == 1
    assert by_tool["overview_connections"]["data"]["loaded_stale_or_failed_count"] == 1
    assert "FORGED-BROWSER-FACT" not in response.text
    assert "browser-fabrication" not in response.text
    assert "private-resource" not in response.text
    assert all(citation["citation_id"].startswith("tool:") for citation in data["citations"])

    receipt = client.get(
        f"/api/v1/copilot/requests/{body['request_key']}", params=PARAMS, headers=HEADERS
    )
    assert receipt.json()["data"]["status"] == "completed"
    assert receipt.json()["data"]["thread_id"] == data["thread_id"]
    assert receipt.json()["data"]["thread_revision"] == 1
    history = client.get(
        f"/api/v1/copilot/threads/{data['thread_id']}/history",
        params={**PARAMS, "expected_revision": 1},
        headers=HEADERS,
    )
    assert history.status_code == 200, history.text
    turn = history.json()["data"]["turns"][0]
    assert turn["request_key"] == body["request_key"]
    assert turn["observation_status"] == "historical"
    assert "FORGED-BROWSER-FACT" not in history.text


def test_overview_drawer_routes_exact_azure_question_through_canonical_policy(
    overview, monkeypatch
):
    client, _, _, _ = overview
    subscription = "12345678-1234-1234-1234-123456789abc"
    monkeypatch.setenv("AIOPS_AZURE_MCP_URL", "https://example.invalid")
    calls = []

    def execute(**kwargs):
        calls.append(kwargs)
        return copilot.ToolResult(
            status="ok",
            data={"groups": []},
            evidence=(),
        )

    monkeypatch.setattr(
        "operations.orchestration_service.execute_azure_tool", execute
    )
    body = _body(
        question=f"List resource groups in subscription {subscription}",
        requested_scope={"subscription": [subscription]},
    )
    response = client.post(
        PATH,
        json=body,
        params={"subscription": subscription},
        headers=HEADERS,
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["request_key"] == body["request_key"]
    assert data["thread_revision"] == 1
    assert data["selected_tools"] == ["azure_mcp.group_list"]
    assert calls[0]["arguments"] == {"subscription": subscription}
    receipt = client.get(
        f"/api/v1/copilot/requests/{body['request_key']}",
        params={"subscription": subscription},
        headers=HEADERS,
    )
    assert receipt.json()["data"]["status"] == "completed"


def test_scope_and_principal_are_checked_before_admission_or_source_reads(overview):
    client, _, _, context = overview
    unauthenticated = client.post(PATH, json=_body(), params=PARAMS)
    assert unauthenticated.status_code == 401
    _assert_no_rejection_signal(unauthenticated)
    wrong_body = _body(requested_scope={"subscription": ["sub-b"]})
    mismatch = client.post(PATH, json=wrong_body, params=PARAMS, headers=HEADERS)
    assert mismatch.status_code == 400
    _assert_rejected_before_admission(mismatch, wrong_body["request_key"])
    reader = {"Authorization": f"Bearer {OTHER_TOKEN}"}
    denied = client.post(
        PATH,
        json=_body(requested_scope={"subscription": ["sub-b"]}),
        params={"subscription": "sub-b"},
        headers=reader,
    )
    assert denied.status_code == 403
    _assert_no_rejection_signal(denied)
    context.situation_provider.assert_not_called()
    rejection = client.get(
        f"/api/v1/copilot/requests/{wrong_body['request_key']}",
        params=PARAMS,
        headers=HEADERS,
    )
    assert rejection.status_code == 200
    assert rejection.json()["data"]["status"] == "rejected_before_admission"

    corrected = {**wrong_body, "requested_scope": {"subscription": ["sub-a"]}}
    reused = client.post(PATH, json=corrected, params=PARAMS, headers=HEADERS)
    assert reused.status_code == 409
    _assert_no_rejection_signal(reused)
    context.situation_provider.assert_not_called()
    fresh = client.post(PATH, json=_body(), params=PARAMS, headers=HEADERS)
    assert fresh.status_code == 200
    assert context.situation_provider.call_count == 1


def test_body_scope_denial_fences_only_the_authenticated_key(overview):
    client, _, _, context = overview
    body = _body(requested_scope={"subscription": ["sub-b"]})
    reader = {"Authorization": f"Bearer {OTHER_TOKEN}"}
    response = client.post(PATH, json=body, params=PARAMS, headers=reader)
    assert response.status_code == 403
    _assert_rejected_before_admission(response, body["request_key"])
    context.situation_provider.assert_not_called()

    accepted = _body()
    assert client.post(PATH, json=accepted, params=PARAMS, headers=reader).status_code == 200
    calls = context.situation_provider.call_count
    reused = client.post(
        PATH,
        json={**accepted, "requested_scope": {"subscription": ["sub-b"]}},
        params=PARAMS,
        headers=reader,
    )
    assert reused.status_code == 403
    _assert_no_rejection_signal(reused)
    receipt = client.get(
        f"/api/v1/copilot/requests/{accepted['request_key']}", params=PARAMS, headers=reader
    )
    assert receipt.json()["data"]["status"] == "completed"
    assert context.situation_provider.call_count == calls


def test_missing_thread_and_narrowed_continuation_are_fenced_before_admission(overview):
    client, _, _, context = overview
    missing = _body(thread_id=f"thr-{'b' * 32}", expected_thread_revision=1)
    response = client.post(PATH, json=missing, params=PARAMS, headers=HEADERS)
    assert response.status_code == 404
    _assert_rejected_before_admission(response, missing["request_key"])
    context.situation_provider.assert_not_called()

    first = client.post(PATH, json=_body(), params=PARAMS, headers=HEADERS).json()["data"]
    calls = context.situation_provider.call_count
    narrowed_scope = {"subscription": ["sub-a"], "environment": ["prod"]}
    narrowed = _body(
        requested_scope=narrowed_scope,
        thread_id=first["thread_id"],
        expected_thread_revision=1,
    )
    response = client.post(
        PATH,
        json=narrowed,
        params={"subscription": "sub-a", "environment": "prod"},
        headers=HEADERS,
    )
    assert response.status_code == 409
    _assert_rejected_before_admission(response, narrowed["request_key"])
    assert context.situation_provider.call_count == calls


def test_scoped_principal_can_use_effective_authorized_scope_for_recovery(overview):
    client, _, _, _ = overview
    headers = {"Authorization": f"Bearer {OTHER_TOKEN}"}
    body = _body(requested_scope={})
    response = client.post(PATH, json=body, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["scope"] == {"subscription": ["sub-a"]}
    receipt = client.get(f"/api/v1/copilot/requests/{body['request_key']}", headers=headers)
    assert receipt.status_code == 200
    assert receipt.json()["data"]["status"] == "completed"


def test_scoped_principal_can_inspect_rejection_at_effective_scope(overview):
    client, _, _, context = overview
    headers = {"Authorization": f"Bearer {OTHER_TOKEN}"}
    body = _body(requested_scope={"subscription": ["sub-b"]})
    response = client.post(PATH, json=body, headers=headers)
    assert response.status_code == 403
    _assert_rejected_before_admission(response, body["request_key"])
    receipt = client.get(f"/api/v1/copilot/requests/{body['request_key']}", headers=headers)
    assert receipt.status_code == 200
    assert receipt.json()["scope"] == {"subscription": ["sub-a"]}
    assert receipt.json()["data"]["status"] == "rejected_before_admission"
    context.situation_provider.assert_not_called()


@pytest.mark.parametrize(
    ("dimension", "unavailable"),
    [
        ("region", {"network", "connections"}),
        ("support_team", {"network", "vulnerabilities", "connections"}),
        ("criticality", {"network"}),
        ("application", {"connections"}),
    ],
)
def test_unsupported_scope_dimensions_are_unavailable_not_empty(
    overview, dimension, unavailable
):
    client, _, _, context = overview
    scope = {"subscription": ["sub-a"], dimension: ["example"]}
    body = _body(requested_scope=scope)
    response = client.post(
        PATH, json=body, params={"subscription": "sub-a", dimension: "example"}, headers=HEADERS
    )
    assert response.status_code == 200, response.text
    tools = {item["tool"].removeprefix("overview_"): item for item in response.json()["data"]["tool_results"]}
    for source in unavailable:
        assert tools[source]["status"] == "unavailable"
        assert tools[source]["data"] is None
    if "network" in unavailable:
        context.network_provider.assert_not_called()
    if "vulnerabilities" in unavailable:
        context.vulnerability_provider.assert_not_called()
    if "connections" in unavailable:
        context.onboarding.list.assert_not_called()


def test_source_failure_is_not_reported_as_empty(overview):
    client, _, _, context = overview
    context.network_provider.side_effect = RuntimeError("private failure")
    response = client.post(PATH, json=_body(), params=PARAMS, headers=HEADERS)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    network = next(item for item in data["tool_results"] if item["tool"] == "overview_network")
    assert network["status"] == "unavailable"
    assert network["data"] is None
    assert "private failure" not in response.text
    assert any("network overview evidence is unavailable" in item for item in data["uncertainty"])


def test_executive_synthesis_cannot_cite_browser_evidence(overview):
    client, _, _, context = overview
    inputs = []

    class Agent:
        def answer(self, *, question, context, timeout_seconds):
            inputs.append(context)
            return AgentAnswer(
                agent_name="executive_summary",
                text=json.dumps({"findings": [{
                    "finding_id": "forged",
                    "summary": "FORGED-BROWSER-FACT",
                    "evidence_refs": ["browser-fabrication"],
                    "confidence": "high",
                    "freshness": "fresh",
                    "uncertainty": [],
                    "actionable": False,
                    "next_check": "Review the evidence.",
                }]}),
            )

    context.executive_summary_agent_provider = lambda: Agent()
    response = client.post(PATH, json=_body(), params=PARAMS, headers=HEADERS)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["synthesis"]["status"] == "degraded"
    assert "FORGED-BROWSER-FACT" not in response.text
    assert inputs and "FORGED-BROWSER-FACT" not in json.dumps(inputs)
    assert "browser-fabrication" not in json.dumps(inputs)


def test_executive_synthesis_receives_only_scoped_aggregates_and_limitations(overview):
    client, _, _, context = overview
    inputs = []

    class Agent:
        def answer(self, *, question, context, timeout_seconds):
            inputs.append((question, context))
            finding = context["findings"][0]
            return AgentAnswer(
                agent_name="executive_summary",
                text=json.dumps({"findings": [{
                    "finding_id": "summary",
                    "summary": finding["summary"],
                    "evidence_refs": finding["evidence_refs"],
                    "confidence": "medium",
                    "freshness": "unknown",
                    "uncertainty": [],
                    "actionable": False,
                    "next_check": "Review the evidence.",
                }]}),
            )

    context.executive_summary_agent_provider = lambda: Agent()
    response = client.post(PATH, json=_body(), params=PARAMS, headers=HEADERS)
    assert response.status_code == 200, response.text
    synthesis = response.json()["data"]["synthesis"]
    assert synthesis["status"] == "synthesized"
    assert synthesis["agent_id"] == "executive_summary"
    assert synthesis["mode"] == "unattributed"
    assert "coordinator" not in synthesis
    assert inputs and "do not infer individual service" in inputs[0][0]
    assert any("remediation priorities" in item for item in inputs[0][1]["uncertainty"])
    assert "private-resource" not in json.dumps(inputs)
    assert "FORGED-BROWSER-FACT" not in json.dumps(inputs)
    assert synthesis["claims"][0]["evidence_refs"][0].startswith("tool:")


@pytest.mark.parametrize("model", ["model-v1", ""])
def test_overview_retains_only_verified_foundry_attribution(overview, monkeypatch, model):
    client, _, _, context = overview
    agent = FoundryPromptAgent(
        project_endpoint="https://example.test",
        agent_name="executive-agent",
        specialist_id="executive_summary",
        agent_version="2",
    )
    metadata = {
        "name": "executive-agent",
        "version": "2",
        "definition": {"kind": "prompt", "tools": []},
    }
    monkeypatch.setattr(agent._tokens, "token", lambda: "test-token")
    monkeypatch.setattr(
        "operations.foundry_agent.urllib.request.urlopen",
        lambda *_args, **_kwargs: io.BytesIO(json.dumps(metadata).encode()),
    )
    captured = {}

    def build_prompt(question, context):
        captured.update(context)
        return "synthetic prompt"

    def post(_path, payload, **_kwargs):
        assert payload["tool_choice"] == "none"
        finding = captured["findings"][0]
        text = json.dumps({"findings": [{
            "finding_id": "summary",
            "summary": finding["summary"],
            "evidence_refs": finding["evidence_refs"],
            "confidence": "medium",
            "freshness": "unknown",
            "uncertainty": [],
            "actionable": False,
            "next_check": "Review the evidence.",
        }]})
        return {
            "agent_reference": {"name": "executive-agent", "version": "2"},
            "model": model,
            "output_text": text,
        }

    monkeypatch.setattr(agent, "build_prompt", build_prompt)
    monkeypatch.setattr(agent, "_post", post)
    context.executive_summary_agent_provider = lambda: agent
    response = client.post(PATH, json=_body(), params=PARAMS, headers=HEADERS)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    synthesis = data["synthesis"]
    assert synthesis["status"] == "synthesized"
    if model:
        assert synthesis["mode"] == "foundry"
        assert synthesis["coordinator"] == {
            "name": "executive-agent", "version": "2", "model": model,
        }
    else:
        assert synthesis["mode"] == "unattributed"
        assert "coordinator" not in synthesis
    history = client.get(
        f"/api/v1/copilot/threads/{data['thread_id']}/history",
        params=PARAMS,
        headers=HEADERS,
    )
    assert history.json()["data"]["turns"][0]["synthesis"] == synthesis


def test_loaded_page_truncation_is_explicit(overview):
    client, _, _, context = overview
    provider = SituationReadProvider(
        None,
        situations=[
            {"situation_id": str(index), "priority": "P1", "subscription": "sub-a"}
            for index in range(105)
        ],
    )
    context.situation_provider.return_value = provider
    response = client.post(PATH, json=_body(), params=PARAMS, headers=HEADERS)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    situation = next(item for item in data["tool_results"] if item["tool"] == "overview_situations")
    assert situation["data"] == {"loaded_count": 100, "total_count": 105, "loaded_p1_count": 100}
    assert any("limited to the first 100" in item for item in data["uncertainty"])


def test_delegated_user_binding_applies_to_overview_receipts_and_threads(overview):
    client, _, _, _ = overview
    tenant = "00000000-0000-0000-0000-000000000001"
    first = DelegatedFabricUserIdentity(
        "admin@example.com", tenant, "00000000-0000-0000-0000-000000000002"
    )
    second = DelegatedFabricUserIdentity(
        "admin@example.com", tenant, "00000000-0000-0000-0000-000000000003"
    )
    client.app.dependency_overrides[get_delegated_user] = lambda: first
    body = _body()
    response = client.post(PATH, json=body, params=PARAMS, headers=HEADERS)
    assert response.status_code == 200, response.text
    thread_id = response.json()["data"]["thread_id"]
    client.app.dependency_overrides[get_delegated_user] = lambda: second
    assert client.get(
        f"/api/v1/copilot/requests/{body['request_key']}", params=PARAMS, headers=HEADERS
    ).status_code == 404
    assert client.get(
        f"/api/v1/copilot/threads/{thread_id}/history", params=PARAMS, headers=HEADERS
    ).status_code == 404
    client.app.dependency_overrides[get_delegated_user] = lambda: first
    assert client.get(
        f"/api/v1/copilot/requests/{body['request_key']}", params=PARAMS, headers=HEADERS
    ).status_code == 200


def test_rejection_receipt_requires_the_original_delegated_user(overview):
    client, _, _, context = overview
    tenant = "00000000-0000-0000-0000-000000000001"
    first = DelegatedFabricUserIdentity(
        "admin@example.com", tenant, "00000000-0000-0000-0000-000000000002"
    )
    second = DelegatedFabricUserIdentity(
        "admin@example.com", tenant, "00000000-0000-0000-0000-000000000003"
    )
    client.app.dependency_overrides[get_delegated_user] = lambda: first
    body = _body(requested_scope={"subscription": ["sub-b"]})
    assert client.post(PATH, json=body, params=PARAMS, headers=HEADERS).status_code == 400
    receipt_path = f"/api/v1/copilot/requests/{body['request_key']}"
    client.app.dependency_overrides[get_delegated_user] = lambda: second
    assert client.get(receipt_path, params=PARAMS, headers=HEADERS).status_code == 404
    client.app.dependency_overrides[get_delegated_user] = lambda: None
    assert client.get(receipt_path, params=PARAMS, headers=HEADERS).status_code == 404
    client.app.dependency_overrides[get_delegated_user] = lambda: first
    receipt = client.get(receipt_path, params=PARAMS, headers=HEADERS)
    assert receipt.status_code == 200
    assert receipt.json()["data"]["status"] == "rejected_before_admission"
    context.situation_provider.assert_not_called()


def test_exact_continuation_and_foreign_receipts(overview):
    client, _, _, context = overview
    first = client.post(PATH, json=_body(), params=PARAMS, headers=HEADERS).json()["data"]
    second_body = _body(thread_id=first["thread_id"], expected_thread_revision=1)
    second = client.post(PATH, json=second_body, params=PARAMS, headers=HEADERS)
    assert second.status_code == 200, second.text
    assert second.json()["data"]["thread_id"] == first["thread_id"]
    assert second.json()["data"]["thread_revision"] == 2
    assert any("not used as context" in item for item in second.json()["data"]["uncertainty"])
    calls = context.situation_provider.call_count
    stale_body = {**second_body, "request_key": _key()}
    stale = client.post(PATH, json=stale_body, params=PARAMS, headers=HEADERS)
    assert stale.status_code == 409
    _assert_rejected_before_admission(stale, stale_body["request_key"])
    reused = client.post(
        PATH,
        json={**stale_body, "expected_thread_revision": 2},
        params=PARAMS,
        headers=HEADERS,
    )
    assert reused.status_code == 409
    _assert_no_rejection_signal(reused)
    receipt = client.get(
        f"/api/v1/copilot/requests/{stale_body['request_key']}", params=PARAMS, headers=HEADERS
    )
    assert receipt.status_code == 200
    assert receipt.json()["data"]["status"] == "rejected_before_admission"
    already_accepted = client.post(PATH, json=second_body, params=PARAMS, headers=HEADERS)
    assert already_accepted.status_code == 409
    _assert_no_rejection_signal(already_accepted)
    assert context.situation_provider.call_count == calls
    reader = {"Authorization": f"Bearer {OTHER_TOKEN}"}
    assert client.get(
        f"/api/v1/copilot/requests/{second_body['request_key']}", params=PARAMS, headers=reader
    ).status_code == 404
    assert client.get(
        f"/api/v1/copilot/threads/{first['thread_id']}/history", params=PARAMS, headers=reader
    ).status_code == 404


def test_rejects_missing_keys_and_unsupported_resource_pages(overview):
    client, _, _, context = overview
    missing_key = _body()
    del missing_key["request_key"]
    assert client.post(PATH, json=missing_key, params=PARAMS, headers=HEADERS).status_code == 400
    wrong_page = _body()
    wrong_page["snapshot"]["page_id"] = "another-resource-page"
    assert client.post(PATH, json=wrong_page, params=PARAMS, headers=HEADERS).status_code == 400
    continuation_without_revision = _body(thread_id=f"thr-{'a' * 32}")
    assert client.post(
        PATH, json=continuation_without_revision, params=PARAMS, headers=HEADERS
    ).status_code == 400
    context.situation_provider.assert_not_called()


def test_duplicate_overlapping_keys_dispatch_once(overview, monkeypatch):
    client, _, _, context = overview
    entered, finish = Event(), Event()
    original = copilot.read_overview

    def blocked(**kwargs):
        entered.set()
        assert finish.wait(timeout=10)
        return original(**kwargs)

    monkeypatch.setattr(copilot, "read_overview", blocked)
    body = _body()
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(client.post, PATH, json=body, params=PARAMS, headers=HEADERS)
        assert entered.wait(timeout=10)
        try:
            duplicate = client.post(PATH, json=body, params=PARAMS, headers=HEADERS)
            assert duplicate.status_code == 409
            _assert_no_rejection_signal(duplicate)
            mismatch = client.post(
                PATH,
                json={**body, "requested_scope": {"subscription": ["sub-b"]}},
                params=PARAMS,
                headers=HEADERS,
            )
            assert mismatch.status_code == 400
            _assert_no_rejection_signal(mismatch)
            receipt = client.get(
                f"/api/v1/copilot/requests/{body['request_key']}", params=PARAMS, headers=HEADERS
            )
            assert receipt.json()["data"]["status"] == "accepted_outcome_unconfirmed"
        finally:
            finish.set()
        assert first.result(timeout=10).status_code == 200
    assert context.situation_provider.call_count == 1


def test_rejection_fence_wins_before_a_concurrent_admission(overview, monkeypatch):
    client, _, documents, context = overview
    entered, finish = Event(), Event()
    original = documents.create_only
    dispatch = Mock(wraps=copilot.read_overview)
    monkeypatch.setattr(copilot, "read_overview", dispatch)

    def blocked_admission_create(name, payload):
        if name.startswith("copilot-requests/") and payload["status"] == "accepted_outcome_unconfirmed":
            entered.set()
            assert finish.wait(timeout=10)
        return original(name, payload)

    monkeypatch.setattr(documents, "create_only", blocked_admission_create)
    body = _body()
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(client.post, PATH, json=body, params=PARAMS, headers=HEADERS)
        assert entered.wait(timeout=10)
        try:
            mismatch = client.post(
                PATH,
                json={**body, "requested_scope": {"subscription": ["sub-b"]}},
                params=PARAMS,
                headers=HEADERS,
            )
            assert mismatch.status_code == 400
            _assert_rejected_before_admission(mismatch, body["request_key"])
            receipt = client.get(
                f"/api/v1/copilot/requests/{body['request_key']}", params=PARAMS, headers=HEADERS
            )
            assert receipt.status_code == 200
            assert receipt.json()["data"]["status"] == "rejected_before_admission"
            context.situation_provider.assert_not_called()
            dispatch.assert_not_called()
        finally:
            finish.set()
        rejected = first.result(timeout=10)
        assert rejected.status_code == 409
        _assert_no_rejection_signal(rejected)
    context.situation_provider.assert_not_called()


def test_conflict_after_admission_never_emits_a_rejection_signal(overview, monkeypatch):
    client, store, _, context = overview
    body = _body()

    def conflict(*_args, **_kwargs):
        raise ThreadRevisionConflict(current_revision=0)

    monkeypatch.setattr(store, "create", conflict)
    response = client.post(PATH, json=body, params=PARAMS, headers=HEADERS)
    assert response.status_code == 409
    _assert_no_rejection_signal(response)
    receipt = client.get(
        f"/api/v1/copilot/requests/{body['request_key']}", params=PARAMS, headers=HEADERS
    )
    assert receipt.json()["data"]["status"] == "accepted_outcome_unconfirmed"
    context.situation_provider.assert_not_called()


def test_expired_key_is_not_misreported_as_definitely_unadmitted(overview):
    client, _, _, context = overview
    expired = f"req-{int((time.time() - 3600) * 1000)}-{uuid.uuid4().hex}"
    body = _body(request_key=expired, requested_scope={"subscription": ["sub-b"]})
    response = client.post(PATH, json=body, params=PARAMS, headers=HEADERS)
    assert response.status_code == 400
    _assert_no_rejection_signal(response)
    context.situation_provider.assert_not_called()


def test_unconfirmed_rejection_write_never_emits_a_signal(overview, monkeypatch):
    client, _, documents, context = overview
    original = documents.create_only

    def lost_response(name, payload):
        result = original(name, payload)
        if name.startswith("copilot-requests/"):
            raise TimeoutError("synthetic lost rejection write response")
        return result

    monkeypatch.setattr(documents, "create_only", lost_response)
    body = _body(requested_scope={"subscription": ["sub-b"]})
    response = client.post(PATH, json=body, params=PARAMS, headers=HEADERS)
    assert response.status_code == 400
    _assert_no_rejection_signal(response)
    receipt = client.get(
        f"/api/v1/copilot/requests/{body['request_key']}", params=PARAMS, headers=HEADERS
    )
    assert receipt.status_code == 200
    assert receipt.json()["data"]["status"] == "rejected_before_admission"
    reused = client.post(
        PATH,
        json={**body, "requested_scope": {"subscription": ["sub-a"]}},
        params=PARAMS,
        headers=HEADERS,
    )
    assert reused.status_code == 409
    _assert_no_rejection_signal(reused)
    context.situation_provider.assert_not_called()


def test_lost_rejection_response_has_read_only_exact_scoped_receipt(overview, monkeypatch):
    client, _, documents, context = overview
    dispatch = Mock(wraps=copilot.read_overview)
    monkeypatch.setattr(copilot, "read_overview", dispatch)
    body = _body(requested_scope={"subscription": ["sub-b"]})
    response = client.post(PATH, json=body, params=PARAMS, headers=HEADERS)
    assert response.status_code == 400
    _assert_rejected_before_admission(response, body["request_key"])
    # Treat the response as lost: recovery may only read the durable marker.
    create = Mock(side_effect=AssertionError("recovery attempted to create a document"))
    write = Mock(side_effect=AssertionError("recovery attempted to update a document"))
    delete = Mock(side_effect=AssertionError("recovery attempted to delete a document"))
    monkeypatch.setattr(documents, "create_only", create)
    monkeypatch.setattr(documents, "write", write)
    monkeypatch.setattr(documents, "delete", delete)

    path = f"/api/v1/copilot/requests/{body['request_key']}"
    receipt = client.get(path, params=PARAMS, headers=HEADERS)
    assert receipt.status_code == 200
    assert receipt.json()["data"] == {
        "request_key": body["request_key"],
        "status": "rejected_before_admission",
        "durability": "durable",
        "thread_id": "",
        "thread_revision": 0,
    }
    assert any("no provider work was dispatched" in warning.lower()
               for warning in receipt.json()["warnings"])
    assert client.get(path, params={"subscription": "sub-b"}, headers=HEADERS).status_code == 404
    assert client.get(
        path, params=PARAMS, headers={"Authorization": f"Bearer {OTHER_TOKEN}"}
    ).status_code == 404
    assert client.get(
        f"/api/v1/copilot/requests/{_key()}", params=PARAMS, headers=HEADERS
    ).status_code == 404
    assert client.get(path, params=PARAMS).status_code == 401
    create.assert_not_called()
    write.assert_not_called()
    delete.assert_not_called()
    context.situation_provider.assert_not_called()
    dispatch.assert_not_called()


def test_expired_rejection_receipt_is_not_visible_or_renewed(overview):
    client, _, documents, context = overview
    accepted_at = time.time() - RECEIPT_TTL_SECONDS - 2
    key = f"req-{int(accepted_at * 1000)}-{uuid.uuid4().hex}"
    CopilotRequestStore(documents, clock=lambda: accepted_at).reject_before_admission(
        "admin@example.com", key, Scope.from_mapping(PARAMS), {"question": "not stored"}
    )
    assert client.get(
        f"/api/v1/copilot/requests/{key}", params=PARAMS, headers=HEADERS
    ).status_code == 404
    context.situation_provider.assert_not_called()


def test_completion_failure_retains_correlatable_history_without_redispatch(overview, monkeypatch):
    client, _, documents, context = overview
    original = documents.write

    def fail_receipt(name, payload, *, expected_revision):
        if name.startswith("copilot-requests/"):
            raise OSError("receipt failure")
        return original(name, payload, expected_revision=expected_revision)

    monkeypatch.setattr(documents, "write", fail_receipt)
    body = _body()
    assert client.post(PATH, json=body, params=PARAMS, headers=HEADERS).status_code == 503
    receipt = client.get(
        f"/api/v1/copilot/requests/{body['request_key']}", params=PARAMS, headers=HEADERS
    )
    assert receipt.json()["data"]["status"] == "accepted_outcome_unconfirmed"
    assert client.post(PATH, json=body, params=PARAMS, headers=HEADERS).status_code == 409
    threads = client.get("/api/v1/copilot/threads", params=PARAMS, headers=HEADERS)
    thread_id = threads.json()["data"]["threads"][0]["thread_id"]
    history = client.get(
        f"/api/v1/copilot/threads/{thread_id}/history", params=PARAMS, headers=HEADERS
    )
    assert history.json()["data"]["turns"][0]["request_key"] == body["request_key"]
    assert context.situation_provider.call_count == 1


def test_concurrent_revision_conflict_is_not_silently_rebased(overview, monkeypatch):
    client, store, _, context = overview
    first = client.post(PATH, json=_body(), params=PARAMS, headers=HEADERS).json()["data"]
    original = copilot.read_overview

    def concurrent_turn(**kwargs):
        result = original(**kwargs)
        store.append(
            first["thread_id"],
            "admin@example.com",
            Scope.from_mapping({"subscription": ["sub-a"]}),
            {"question": "another turn"},
            expected_revision=1,
        )
        return result

    monkeypatch.setattr(copilot, "read_overview", concurrent_turn)
    body = _body(thread_id=first["thread_id"], expected_thread_revision=1)
    response = client.post(PATH, json=body, params=PARAMS, headers=HEADERS)
    assert response.status_code == 409, response.text
    _assert_no_rejection_signal(response)
    receipt = client.get(
        f"/api/v1/copilot/requests/{body['request_key']}", params=PARAMS, headers=HEADERS
    )
    assert receipt.json()["data"]["status"] == "accepted_outcome_unconfirmed"
    assert client.post(PATH, json=body, params=PARAMS, headers=HEADERS).status_code == 409
    assert context.situation_provider.call_count == 2


def test_no_durable_admission_fails_before_source_reads(overview, monkeypatch):
    client, _, _, context = overview
    monkeypatch.setattr(copilot, "investigation_thread_store", InvestigationThreadStore)
    response = client.post(PATH, json=_body(), params=PARAMS, headers=HEADERS)
    assert response.status_code == 503
    _assert_no_rejection_signal(response)
    context.situation_provider.assert_not_called()


def test_scope_mismatch_without_a_durable_fence_has_no_rejection_signal(overview, monkeypatch):
    client, _, _, context = overview
    monkeypatch.setattr(copilot, "investigation_thread_store", InvestigationThreadStore)
    body = _body(requested_scope={"subscription": ["sub-b"]})
    response = client.post(PATH, json=body, params=PARAMS, headers=HEADERS)
    assert response.status_code == 400
    _assert_no_rejection_signal(response)
    context.situation_provider.assert_not_called()
