from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import httpx
import pytest

from api.rbac import Authorizer, Grant, Principal
from api.scope import Scope
from operations.azure_mcp import (
    ACTIVITY_LOG_LIST,
    ADVISOR_LIST,
    ADVISOR_SUMMARY,
    COMPUTE_VM_GET,
    COST_SUMMARY,
    DEPLOYMENT_STATUS,
    FUNCTIONAPP_GET,
    GROUP_LIST,
    HEALTH_EVENTS_LIST,
    POLICY_ASSIGNMENT_LIST,
    RESOURCE_GRAPH_QUERY,
    RESOURCE_HEALTH_GET,
    RESOURCE_LOG_QUERY,
    ROLE_ASSIGNMENT_LIST,
    SERVICE_GUIDE,
    SUBSCRIPTION_LIST,
    WEBAPP_GET,
    AzureMcpClient,
    AzureMcpProtocolError,
    execute_azure_tool,
    execute_group_list,
)
from operations.orchestration_contract import (
    COVERAGE_CITATION_ID,
    CandidatePlan,
    EvidenceSnapshotV2,
    InvestigationRequest,
    SnapshotCoverage,
    SpecialistStep,
    ToolCallCandidate,
)
from operations.orchestration_policy import OrchestrationPolicy, PolicyViolation
from operations.orchestration_service import execute_from_question
from operations.tools import STATUS_DENIED, STATUS_OK
from tests.copilot_authorization_fixtures import (
    enable_authorized_canary,
    rollout_decision_for_test,
)

SUB_A = "11111111-1111-4111-8111-111111111111"
SUB_B = "22222222-2222-4222-8222-222222222222"
AUDIENCE = "api://33333333-3333-4333-8333-333333333333"


@pytest.fixture(autouse=True)
def _canonical_rollout(monkeypatch):
    enable_authorized_canary(monkeypatch)


def _execute_question(question: str, *, principal: Principal, **kwargs):
    return execute_from_question(
        question,
        principal_subject=principal.subject,
        principal=principal,
        rollout_decision=rollout_decision_for_test(
            principal_subject=principal.subject
        ),
        **kwargs,
    )


class GroupProvider:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.timeouts: list[float] = []
        self.resolutions = 0

    def group_list(
        self, subscription: str, *, timeout_seconds: float
    ) -> list[dict[str, str]]:
        assert timeout_seconds > 0
        self.calls.append(subscription)
        self.timeouts.append(timeout_seconds)
        return [
            {
                "id": f"/subscriptions/{subscription}/resourceGroups/rg",
                "name": "rg",
                "location": "westus",
            }
        ]


def _principal(*grants: Grant) -> Principal:
    return Principal(subject="user", grants=grants)


def _context(provider: GroupProvider) -> SimpleNamespace:
    def resolve():
        provider.resolutions += 1
        return provider

    return SimpleNamespace(authorizer=Authorizer(), azure_mcp_provider=resolve)


def _call(
    provider: GroupProvider,
    *,
    principal: Principal | None,
    scope: Scope,
    specialist_id: str = "network",
    subscription: str = SUB_A,
):
    return execute_group_list(
        arguments={"subscription": subscription},
        scope=scope,
        specialist_id=specialist_id,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )


def test_group_list_runs_through_canonical_hint_with_principal_scope():
    provider = GroupProvider()
    result = _execute_question(
        "List resource groups.",
        scope=Scope({"subscription": [SUB_A]}),
        context=_context(provider),
        principal=_principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
        hint_tool=GROUP_LIST,
        hint_arguments={"subscription": SUB_A},
    )

    assert provider.calls == [SUB_A]
    assert result.tool_results[0]["tool"] == GROUP_LIST
    assert result.tool_results[0]["status"] == STATUS_OK
    assert result.tool_results[0]["data"]["groups"][0]["name"] == "rg"


@pytest.mark.parametrize(
    ("caller_budget", "minimum_timeout", "maximum_timeout"),
    [(None, 5, 20), (2, 0, 2)],
)
def test_azure_hint_respects_caller_deadline(
    caller_budget, minimum_timeout, maximum_timeout
):
    provider = GroupProvider()
    result = _execute_question(
        "List resource groups.",
        scope=Scope({"subscription": [SUB_A]}),
        context=_context(provider),
        principal=_principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
        hint_tool=GROUP_LIST,
        hint_arguments={"subscription": SUB_A},
        max_wall_seconds=caller_budget,
    )

    assert result.tool_results[0]["status"] == STATUS_OK
    assert minimum_timeout < provider.timeouts[0] <= maximum_timeout


def test_group_list_http_hint_uses_canonical_path_when_rollout_authorized(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_api_copilot import HEADERS, _context

    from api.app import create_app

    provider = GroupProvider()
    context = _context(tmp_path, None)
    context.azure_mcp_provider = lambda: provider
    client = TestClient(create_app(context), raise_server_exceptions=False)
    response = client.post(
        "/api/v1/copilot/investigate",
        headers=HEADERS,
        params={"subscription": SUB_A},
        json={
            "question": "List resource groups.",
            "tool": GROUP_LIST,
            "tool_arguments": {"subscription": SUB_A},
        },
    )
    assert response.status_code == 200
    assert provider.calls == [SUB_A]
    assert response.json()["data"]["tool_calls"][0]["status"] == STATUS_OK


def test_azure_hint_is_rejected_when_rollout_is_not_canonical(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_api_copilot import HEADERS, _context

    from api.app import create_app

    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", "deterministic")
    provider = GroupProvider()
    context = _context(tmp_path, None)
    context.azure_mcp_provider = lambda: provider
    client = TestClient(create_app(context), raise_server_exceptions=False)
    response = client.post(
        "/api/v1/copilot/investigate",
        headers=HEADERS,
        params={"subscription": SUB_A},
        json={
            "question": "List resource groups.",
            "tool": GROUP_LIST,
            "tool_arguments": {"subscription": SUB_A},
        },
    )
    assert response.status_code == 400
    assert provider.calls == []


def test_group_list_http_denies_cross_subscription_before_provider(
    tmp_path, monkeypatch
):
    from fastapi.testclient import TestClient
    from test_api_copilot import HEADERS, TOKEN, _context

    from api.app import create_app

    provider = GroupProvider()
    context = _context(
        tmp_path,
        None,
        principals={
            TOKEN: _principal(Grant("reader", Scope({"subscription": [SUB_A]})))
        },
    )
    context.azure_mcp_provider = lambda: provider
    client = TestClient(create_app(context), raise_server_exceptions=False)
    response = client.post(
        "/api/v1/copilot/investigate",
        headers=HEADERS,
        params={"subscription": SUB_B},
        json={
            "question": "List resource groups.",
            "tool": GROUP_LIST,
            "tool_arguments": {"subscription": SUB_B},
        },
    )
    assert response.status_code == 403
    assert provider.calls == []


@pytest.mark.parametrize(
    ("principal", "scope", "specialist", "subscription"),
    [
        (None, Scope({"subscription": [SUB_A]}), "network", SUB_A),
        (_principal(), Scope({"subscription": [SUB_A]}), "network", SUB_A),
        (
            _principal(Grant("reader", Scope({"subscription": [SUB_B]}))),
            Scope({"subscription": [SUB_A]}),
            "network",
            SUB_A,
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "network",
            SUB_B,
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A], "business_service": ["payments"]}),
            "network",
            SUB_A,
        ),
        (
            _principal(Grant("reader", Scope({"business_service": ["payments"]}))),
            Scope({"subscription": [SUB_A]}),
            "network",
            SUB_A,
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "executive_summary",
            SUB_A,
        ),
        (
            Principal(subject="other", grants=(Grant("reader"),)),
            Scope({"subscription": [SUB_A]}),
            "network",
            SUB_A,
        ),
        (
            _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
            Scope({"subscription": [SUB_A]}),
            "network",
            SUB_A,
        ),
    ],
)
def test_unauthorized_group_list_never_resolves_provider(
    principal, scope, specialist, subscription
):
    provider = GroupProvider()
    result = _call(
        provider,
        principal=principal,
        scope=scope,
        specialist_id=specialist,
        subscription=subscription,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0
    assert provider.calls == []


def test_policy_rejects_foreign_specialist_before_execution():
    request = InvestigationRequest(
        question="List groups.",
        requested_scope={"subscription": [SUB_A]},
        snapshot=EvidenceSnapshotV2(
            page_kind="network",
            page_id="network",
            coverage=SnapshotCoverage(visible_count=0, total_count=0, complete=False),
        ),
    )
    candidate = CandidatePlan(
        steps=[
            SpecialistStep(
                specialist_id="network",
                tool_calls=[
                    ToolCallCandidate(
                        tool=ADVISOR_LIST,
                        arguments={"subscription": SUB_A},
                        citation_ids=[COVERAGE_CITATION_ID],
                    )
                ],
            )
        ]
    )
    with pytest.raises(PolicyViolation, match="tool_not_granted"):
        OrchestrationPolicy().validate(
            request=request,
            candidate=candidate,
            effective_scope=Scope({"subscription": [SUB_A]}),
        )


@pytest.mark.parametrize(
    "dimension",
    [
        "business_service",
        "application",
        "environment",
        "subscription_connection",
        "owner",
        "support_team",
        "region",
        "criticality",
    ],
)
def test_group_list_denies_each_unsupported_scope_dimension(dimension):
    provider = GroupProvider()
    scope = Scope({"subscription": [SUB_A], dimension: ["restricted"]})
    result = _call(provider, principal=_principal(Grant("reader")), scope=scope)
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0


def test_mcp_client_requires_complete_non_shared_identity_configuration(monkeypatch):
    for name in (
        "AIOPS_AZURE_MCP_URL",
        "AIOPS_AZURE_MCP_AUDIENCE",
        "AIOPS_AZURE_MCP_API_CLIENT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    assert AzureMcpClient.from_env() is None
    monkeypatch.setenv("AIOPS_AZURE_MCP_URL", "https://example.test/azure-mcp")
    with pytest.raises(ValueError, match="all be configured"):
        AzureMcpClient.from_env()
    monkeypatch.setenv("AIOPS_AZURE_MCP_AUDIENCE", AUDIENCE)
    monkeypatch.setenv("AIOPS_AZURE_MCP_API_CLIENT_ID", SUB_A)
    monkeypatch.setenv("AZURE_CLIENT_ID", SUB_A)
    with pytest.raises(ValueError, match="shared apps identity"):
        AzureMcpClient.from_env()


def test_mcp_client_rejects_invalid_subscription_before_token_acquisition():
    def unexpected_token(_scope):
        pytest.fail("invalid subscription must not acquire a token")

    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(get_token=unexpected_token),
    )
    with pytest.raises(ValueError, match="UUID"):
        client.group_list("not-a-subscription", timeout_seconds=5)


def test_mcp_client_token_timeout_never_dispatches_tool(monkeypatch):
    release = threading.Event()
    entered = threading.Event()

    def blocked_token(_scope):
        entered.set()
        release.wait(timeout=2)
        return SimpleNamespace(token="test-token")

    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **_kwargs: pytest.fail("timed-out token must not dispatch the tool"),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(get_token=blocked_token),
    )
    try:
        with pytest.raises(TimeoutError, match="token request exceeded"):
            client.group_list(SUB_A, timeout_seconds=0.1)
        assert entered.is_set()
    finally:
        release.set()


def _tool_payload(groups):
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "isError": False,
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "status": 200,
                            "results": {"groups": groups},
                        }
                    ),
                }
            ],
        },
    }


@pytest.mark.parametrize("foreign", [False, True])
def test_mcp_client_checks_every_returned_group_subscription(monkeypatch, foreign):
    group_sub = SUB_B if foreign else SUB_A
    seen = []

    def handle(request):
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(
            200,
            json=_tool_payload(
                [
                    {
                        "id": f"/subscriptions/{group_sub}/resourceGroups/rg",
                        "name": "rg",
                        "location": "westus",
                    },
                ]
            ),
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    credential = SimpleNamespace(
        get_token=lambda _scope: SimpleNamespace(token="test-token")
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp", audience=AUDIENCE, credential=credential
    )
    if foreign:
        with pytest.raises(AzureMcpProtocolError, match="outside"):
            client.group_list(SUB_A, timeout_seconds=5)
    else:
        assert client.group_list(SUB_A, timeout_seconds=5)[0]["name"] == "rg"
    assert seen[0]["params"] == {
        "name": "group_list",
        "arguments": {"subscription": SUB_A},
    }


def test_mcp_client_reinitializes_only_for_the_bridge_initialization_error(monkeypatch):
    calls = []

    def handle(request):
        body = json.loads(request.content)
        calls.append(body["method"])
        if len(calls) == 1:
            return httpx.Response(
                503,
                json={
                    "error": "bridge error: Azure MCP child is not initialized; client must reinitialize",
                },
            )
        if body["method"] == "initialize":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {"protocolVersion": "2025-06-18"},
                },
            )
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        return httpx.Response(200, json=_tool_payload([]))

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    assert client.group_list(SUB_A, timeout_seconds=5) == []
    assert calls == [
        "tools/call",
        "initialize",
        "notifications/initialized",
        "tools/call",
    ]


VM_ARGS = {
    "subscription": SUB_A,
    "resource-group": "rg",
    "vm-name": "vm",
}


class VmProvider(GroupProvider):
    def compute_vm_get(self, arguments, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append(arguments)
        return {
            "id": f"/subscriptions/{SUB_A}/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm",
            "name": "vm",
            "location": "westus",
        }


def test_vm_lookup_runs_through_canonical_hint():
    provider = VmProvider()
    result = _execute_question(
        "Inspect VM.",
        scope=Scope({"subscription": [SUB_A]}),
        context=_context(provider),
        principal=_principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
        hint_tool=COMPUTE_VM_GET,
        hint_arguments=VM_ARGS,
    )
    assert provider.calls == [VM_ARGS]
    assert result.tool_results[0]["tool"] == COMPUTE_VM_GET
    assert result.tool_results[0]["status"] == STATUS_OK
    assert result.tool_results[0]["data"]["vm"]["name"] == "vm"


def test_vm_lookup_http_hint_uses_canonical_path_when_rollout_authorized(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_api_copilot import HEADERS, _context

    from api.app import create_app

    provider = VmProvider()
    context = _context(tmp_path, None)
    context.azure_mcp_provider = lambda: provider
    client = TestClient(create_app(context), raise_server_exceptions=False)
    response = client.post(
        "/api/v1/copilot/investigate",
        headers=HEADERS,
        params={"subscription": SUB_A},
        json={
            "question": "Inspect VM.",
            "tool": COMPUTE_VM_GET,
            "tool_arguments": VM_ARGS,
        },
    )
    assert response.status_code == 200
    assert provider.calls == [VM_ARGS]
    assert response.json()["data"]["tool_calls"][0]["status"] == STATUS_OK


@pytest.mark.parametrize(
    ("principal", "scope", "specialist", "arguments"),
    [
        (None, Scope({"subscription": [SUB_A]}), "patch", VM_ARGS),
        (_principal(), Scope({"subscription": [SUB_A]}), "patch", VM_ARGS),
        (
            _principal(Grant("reader", Scope({"subscription": [SUB_B]}))),
            Scope({"subscription": [SUB_A]}),
            "patch",
            VM_ARGS,
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A], "business_service": ["restricted"]}),
            "patch",
            VM_ARGS,
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "network",
            VM_ARGS,
        ),
        (
            _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
            Scope({"subscription": [SUB_A]}),
            "patch",
            VM_ARGS,
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "patch",
            {**VM_ARGS, "subscription": SUB_B},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "patch",
            {**VM_ARGS, "vm-name": "../other"},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "patch",
            {"subscription": SUB_A, "resource-group": "rg"},
        ),
    ],
)
def test_vm_lookup_denies_before_provider(principal, scope, specialist, arguments):
    provider = VmProvider()
    result = execute_azure_tool(
        tool=COMPUTE_VM_GET,
        arguments=arguments,
        scope=scope,
        specialist_id=specialist,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0
    assert provider.calls == []


@pytest.mark.parametrize(
    ("subscription", "group", "name", "valid"),
    [
        (SUB_A, "rg", "vm", True),
        (SUB_B, "rg", "vm", False),
        (SUB_A, "other", "vm", False),
        (SUB_A, "rg", "other", False),
    ],
)
def test_vm_client_requires_exact_resource_id_and_projects_response(
    monkeypatch, subscription, group, name, valid
):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "status": 200,
                                    "results": {
                                        "Vm": {
                                            "id": f"/subscriptions/{subscription}/resourceGroups/{group}/providers/Microsoft.Compute/virtualMachines/{name}",
                                            "name": name,
                                            "location": "westus",
                                            "vmSize": "Standard_D2s_v5",
                                            "osType": None,
                                            "zones": None,
                                            "tags": {"private": "not projected"},
                                        }
                                    },
                                }
                            ),
                        }
                    ]
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    if not valid:
        with pytest.raises(AzureMcpProtocolError, match="outside"):
            client.compute_vm_get(VM_ARGS, timeout_seconds=5)
    else:
        result = client.compute_vm_get(VM_ARGS, timeout_seconds=5)
        assert result["vmSize"] == "Standard_D2s_v5"
        assert "tags" not in result
        assert "osType" not in result
        assert "zones" not in result
    assert seen[0]["params"] == {"name": "compute_vm_get", "arguments": VM_ARGS}


def test_policy_rejects_non_string_subscription_as_invalid_arguments():
    request = InvestigationRequest(
        question="List groups.",
        requested_scope={"subscription": [SUB_A]},
        snapshot=EvidenceSnapshotV2(
            page_kind="network",
            page_id="network",
            coverage=SnapshotCoverage(visible_count=0, total_count=0, complete=False),
        ),
    )
    candidate = CandidatePlan(
        steps=[
            SpecialistStep(
                specialist_id="network",
                tool_calls=[
                    ToolCallCandidate(
                        tool=GROUP_LIST,
                        arguments={"subscription": None},
                        citation_ids=[COVERAGE_CITATION_ID],
                    )
                ],
            )
        ]
    )
    with pytest.raises(PolicyViolation, match="invalid_arguments"):
        OrchestrationPolicy().validate(
            request=request,
            candidate=candidate,
            effective_scope=Scope({"subscription": [SUB_A]}),
        )


RESOURCE_ID = (
    f"/subscriptions/{SUB_A}/resourceGroups/rg/"
    "providers/Microsoft.Compute/virtualMachines/vm"
)
HEALTH_ARGS = {"subscription": SUB_A, "resourceId": RESOURCE_ID}
HEALTH_SUFFIX = "/providers/Microsoft.ResourceHealth/availabilityStatuses/current"


class HealthProvider(GroupProvider):
    def resource_health_get(self, arguments, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append(arguments)
        return [
            {
                "resourceId": RESOURCE_ID + HEALTH_SUFFIX,
                "availabilityState": "Available",
            }
        ]


def test_resource_health_runs_through_canonical_hint():
    provider = HealthProvider()
    result = _execute_question(
        "Check resource health.",
        scope=Scope({"subscription": [SUB_A]}),
        context=_context(provider),
        principal=_principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
        hint_tool=RESOURCE_HEALTH_GET,
        hint_arguments=HEALTH_ARGS,
    )
    assert provider.calls == [HEALTH_ARGS]
    assert result.tool_results[0]["tool"] == RESOURCE_HEALTH_GET
    assert result.tool_results[0]["status"] == STATUS_OK
    assert (
        result.tool_results[0]["data"]["statuses"][0]["availabilityState"]
        == "Available"
    )


@pytest.mark.parametrize(
    ("principal", "scope", "specialist", "arguments"),
    [
        (None, Scope({"subscription": [SUB_A]}), "network", HEALTH_ARGS),
        (_principal(), Scope({"subscription": [SUB_A]}), "network", HEALTH_ARGS),
        (
            _principal(Grant("reader", Scope({"subscription": [SUB_B]}))),
            Scope({"subscription": [SUB_A]}),
            "network",
            HEALTH_ARGS,
        ),
        (
            _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
            Scope({"subscription": [SUB_A]}),
            "network",
            HEALTH_ARGS,
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A], "business_service": ["restricted"]}),
            "network",
            HEALTH_ARGS,
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "patch",
            HEALTH_ARGS,
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "network",
            {**HEALTH_ARGS, "resourceId": RESOURCE_ID.replace(SUB_A, SUB_B)},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "network",
            {**HEALTH_ARGS, "resourceId": RESOURCE_ID + "/children/name"},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "network",
            {**HEALTH_ARGS, "resourceId": RESOURCE_ID + "?x=y"},
        ),
    ],
)
def test_resource_health_denies_before_provider(
    principal, scope, specialist, arguments
):
    provider = HealthProvider()
    result = execute_azure_tool(
        tool=RESOURCE_HEALTH_GET,
        arguments=arguments,
        scope=scope,
        specialist_id=specialist,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0
    assert provider.calls == []


@pytest.mark.parametrize("foreign", [False, True])
def test_health_client_validates_status_resource_and_projects_fields(
    monkeypatch, foreign
):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        resource_id = RESOURCE_ID.replace(SUB_A, SUB_B) if foreign else RESOURCE_ID
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "status": 200,
                                    "results": {
                                        "statuses": [
                                            {
                                                "resourceId": resource_id
                                                + HEALTH_SUFFIX,
                                                "availabilityState": "Available",
                                                "irrelevant": "not projected",
                                            }
                                        ]
                                    },
                                }
                            ),
                        }
                    ]
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    if foreign:
        with pytest.raises(AzureMcpProtocolError, match="outside"):
            client.resource_health_get(HEALTH_ARGS, timeout_seconds=5)
    else:
        assert client.resource_health_get(HEALTH_ARGS, timeout_seconds=5) == [
            {
                "resourceId": RESOURCE_ID + HEALTH_SUFFIX,
                "availabilityState": "Available",
            }
        ]
    assert seen[0]["params"] == {
        "name": "resourcehealth_availability-status_get",
        "arguments": HEALTH_ARGS,
    }


class AdvisorProvider(GroupProvider):
    def advisor_summary(self, subscription, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append(subscription)
        return {
            "groupBy": "category",
            "totalRecommendations": 3,
            "groups": [{"key": "Cost", "label": "Cost", "count": 3}],
        }


def test_advisor_summary_runs_through_canonical_hint():
    provider = AdvisorProvider()
    result = _execute_question(
        "Summarize Advisor recommendations.",
        scope=Scope({"subscription": [SUB_A]}),
        context=_context(provider),
        principal=_principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
        hint_tool=ADVISOR_SUMMARY,
        hint_arguments={"subscription": SUB_A},
    )
    assert provider.calls == [SUB_A]
    assert result.tool_results[0]["status"] == STATUS_OK
    assert result.tool_results[0]["data"]["summary"]["totalRecommendations"] == 3


@pytest.mark.parametrize(
    ("principal", "scope", "specialist", "arguments"),
    [
        (
            None,
            Scope({"subscription": [SUB_A]}),
            "vulnerability",
            {"subscription": SUB_A},
        ),
        (
            _principal(),
            Scope({"subscription": [SUB_A]}),
            "vulnerability",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader", Scope({"subscription": [SUB_B]}))),
            Scope({"subscription": [SUB_A]}),
            "vulnerability",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A], "business_service": ["restricted"]}),
            "vulnerability",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
            Scope({"subscription": [SUB_A]}),
            "vulnerability",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "network",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "vulnerability",
            {"subscription": SUB_B},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "vulnerability",
            {"subscription": SUB_A, "resource": "vm"},
        ),
    ],
)
def test_advisor_summary_denies_before_provider(
    principal, scope, specialist, arguments
):
    provider = AdvisorProvider()
    result = execute_azure_tool(
        tool=ADVISOR_SUMMARY,
        arguments=arguments,
        scope=scope,
        specialist_id=specialist,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0
    assert provider.calls == []


@pytest.mark.parametrize(
    ("group_by", "count", "valid"),
    [
        ("category", 3, True),
        ("resource-type", 3, False),
        ("category", -1, False),
        ("category", True, False),
    ],
)
def test_advisor_client_restricts_grouping_and_validates_buckets(
    monkeypatch, group_by, count, valid
):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "status": 200,
                                    "results": {
                                        "summary": {
                                            "groupBy": group_by,
                                            "totalRecommendations": 3,
                                            "groups": [
                                                {
                                                    "key": "Cost",
                                                    "label": "Cost",
                                                    "count": count,
                                                }
                                            ],
                                        }
                                    },
                                }
                            ),
                        }
                    ]
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    if not valid:
        with pytest.raises(AzureMcpProtocolError, match="malformed"):
            client.advisor_summary(SUB_A, timeout_seconds=5)
    else:
        assert (
            client.advisor_summary(SUB_A, timeout_seconds=5)["groups"][0]["count"] == 3
        )
    assert seen[0]["params"] == {
        "name": "advisor_recommendation_summary",
        "arguments": {"subscription": SUB_A, "group-by": "category"},
    }


class AdvisorListProvider(GroupProvider):
    def advisor_list(self, subscription, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append(subscription)
        return (
            [
                {
                    "id": f"/subscriptions/{subscription}/providers/Microsoft.Advisor/recommendations/one"
                }
            ],
            True,
        )


def test_truncated_empty_advisor_list_is_not_reported_as_empty():
    class TruncatedProvider(AdvisorListProvider):
        def advisor_list(self, subscription, *, timeout_seconds):
            return [], True

    result = execute_azure_tool(
        tool=ADVISOR_LIST,
        arguments={"subscription": SUB_A},
        scope=Scope({"subscription": [SUB_A]}),
        specialist_id="vulnerability",
        principal=_principal(Grant("reader")),
        principal_subject="user",
        context=_context(TruncatedProvider()),
        timeout_seconds=5,
    )
    assert result.status == "unavailable"
    assert result.data["truncated"] is True


def test_advisor_list_runs_through_canonical_hint_and_reports_truncation():
    provider = AdvisorListProvider()
    result = _execute_question(
        "List Advisor recommendations.",
        scope=Scope({"subscription": [SUB_A]}),
        context=_context(provider),
        principal=_principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
        hint_tool=ADVISOR_LIST,
        hint_arguments={"subscription": SUB_A},
    )
    assert provider.calls == [SUB_A]
    assert result.tool_results[0]["status"] == STATUS_OK
    assert result.tool_results[0]["data"]["truncated"] is True
    assert "truncated" in result.tool_results[0]["warning"]


@pytest.mark.parametrize(
    ("principal", "scope", "specialist", "arguments"),
    [
        (
            None,
            Scope({"subscription": [SUB_A]}),
            "vulnerability",
            {"subscription": SUB_A},
        ),
        (
            _principal(),
            Scope({"subscription": [SUB_A]}),
            "vulnerability",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader", Scope({"subscription": [SUB_B]}))),
            Scope({"subscription": [SUB_A]}),
            "vulnerability",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A], "business_service": ["restricted"]}),
            "vulnerability",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
            Scope({"subscription": [SUB_A]}),
            "vulnerability",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "network",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "vulnerability",
            {"subscription": SUB_B},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "vulnerability",
            {"subscription": SUB_A, "resource": "vm"},
        ),
    ],
)
def test_advisor_list_denies_before_provider(principal, scope, specialist, arguments):
    provider = AdvisorListProvider()
    result = execute_azure_tool(
        tool=ADVISOR_LIST,
        arguments=arguments,
        scope=scope,
        specialist_id=specialist,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0
    assert provider.calls == []


@pytest.mark.parametrize(
    ("recommendation_sub", "resource_sub", "resource_tail", "valid"),
    [
        (SUB_A, SUB_A, "", True),
        (SUB_A, SUB_A, "/resourceGroups/rg", True),
        (SUB_B, SUB_A, "", False),
        (SUB_A, SUB_B, "", False),
        (SUB_A, SUB_A, "/../other", False),
    ],
)
def test_advisor_client_checks_recommendation_and_resource_scope(
    monkeypatch, recommendation_sub, resource_sub, resource_tail, valid
):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "status": 200,
                                    "results": {
                                        "areResultsTruncated": True,
                                        "recommendations": [
                                            {
                                                "id": f"/subscriptions/{recommendation_sub}/providers/Microsoft.Advisor/recommendations/one",
                                                "name": "one",
                                                "properties": {
                                                    "resourceMetadata": {
                                                        "resourceId": f"/subscriptions/{resource_sub}{resource_tail}"
                                                    },
                                                    "category": "Cost",
                                                    "shortDescription": {
                                                        "problem": "issue",
                                                        "solution": "fix",
                                                    },
                                                    "extendedProperties": {
                                                        "other": "not projected"
                                                    },
                                                },
                                            }
                                        ],
                                    },
                                }
                            ),
                        }
                    ]
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    if not valid:
        with pytest.raises(AzureMcpProtocolError):
            client.advisor_list(SUB_A, timeout_seconds=5)
    else:
        items, truncated = client.advisor_list(SUB_A, timeout_seconds=5)
        assert truncated
        assert items[0]["resourceId"] == f"/subscriptions/{resource_sub}{resource_tail}"
        assert "extendedProperties" not in items[0]
    assert seen[0]["params"] == {
        "name": "advisor_recommendation_list",
        "arguments": {"subscription": SUB_A},
    }


class RoleProvider(GroupProvider):
    def role_assignment_list(self, subscription, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append(subscription)
        return ([{"scope": f"/subscriptions/{subscription}"}], True)


def test_role_assignments_run_through_canonical_hint():
    provider = RoleProvider()
    result = _execute_question(
        "List role assignments.",
        scope=Scope({"subscription": [SUB_A]}),
        context=_context(provider),
        principal=_principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
        hint_tool=ROLE_ASSIGNMENT_LIST,
        hint_arguments={"subscription": SUB_A},
    )
    assert provider.calls == [SUB_A]
    assert result.tool_results[0]["status"] == STATUS_OK
    assert result.tool_results[0]["data"]["truncated"] is True


@pytest.mark.parametrize(
    ("principal", "scope", "specialist", "arguments"),
    [
        (None, Scope({"subscription": [SUB_A]}), "governance", {"subscription": SUB_A}),
        (
            _principal(),
            Scope({"subscription": [SUB_A]}),
            "governance",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader", Scope({"subscription": [SUB_B]}))),
            Scope({"subscription": [SUB_A]}),
            "governance",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A], "business_service": ["restricted"]}),
            "governance",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
            Scope({"subscription": [SUB_A]}),
            "governance",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "network",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "governance",
            {"subscription": SUB_B},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "governance",
            {"subscription": SUB_A, "scope": "/"},
        ),
    ],
)
def test_role_assignments_deny_before_provider(principal, scope, specialist, arguments):
    provider = RoleProvider()
    result = execute_azure_tool(
        tool=ROLE_ASSIGNMENT_LIST,
        arguments=arguments,
        scope=scope,
        specialist_id=specialist,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0
    assert provider.calls == []


@pytest.mark.parametrize(
    ("scope", "id_sub", "definition", "valid"),
    [
        (
            f"/subscriptions/{SUB_A}",
            SUB_A,
            f"/providers/Microsoft.Authorization/roleDefinitions/{SUB_B}",
            True,
        ),
        (
            f"/subscriptions/{SUB_A}",
            SUB_A,
            f"/subscriptions/{SUB_A}/providers/Microsoft.Authorization/roleDefinitions/{SUB_B}",
            True,
        ),
        (
            f"/subscriptions/{SUB_B}",
            SUB_B,
            f"/providers/Microsoft.Authorization/roleDefinitions/{SUB_B}",
            False,
        ),
        (
            f"/subscriptions/{SUB_A}",
            SUB_B,
            f"/providers/Microsoft.Authorization/roleDefinitions/{SUB_B}",
            False,
        ),
        (
            f"/subscriptions/{SUB_A}",
            SUB_A,
            f"/subscriptions/{SUB_B}/providers/Microsoft.Authorization/roleDefinitions/{SUB_B}",
            False,
        ),
        (
            "/providers/Microsoft.Management/managementGroups/parent",
            SUB_A,
            f"/providers/Microsoft.Authorization/roleDefinitions/{SUB_B}",
            False,
        ),
    ],
)
def test_role_client_rejects_foreign_or_inconsistent_assignments(
    monkeypatch, scope, id_sub, definition, valid
):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        assignment_scope = scope if id_sub == SUB_A else f"/subscriptions/{id_sub}"
        assignment = {
            "id": assignment_scope
            + "/providers/Microsoft.Authorization/roleAssignments/"
            + SUB_A,
            "name": SUB_A,
            "scope": scope,
            "principalId": SUB_B,
            "principalType": "User",
            "roleDefinitionId": definition,
        }
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "status": 200,
                                    "results": {
                                        "areResultsTruncated": True,
                                        "assignments": [assignment],
                                    },
                                }
                            ),
                        }
                    ]
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    if not valid:
        with pytest.raises(AzureMcpProtocolError):
            client.role_assignment_list(SUB_A, timeout_seconds=5)
    else:
        assignments, truncated = client.role_assignment_list(SUB_A, timeout_seconds=5)
        assert truncated
        assert assignments[0]["scope"] == scope
    assert seen[0]["params"] == {
        "name": "role_assignment_list",
        "arguments": {"subscription": SUB_A, "scope": f"/subscriptions/{SUB_A}"},
    }


class HealthEventsProvider(GroupProvider):
    def health_events_list(self, subscription, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append(subscription)
        return [{"title": "Maintenance", "status": "Active"}]


def test_health_events_run_through_canonical_hint():
    provider = HealthEventsProvider()
    result = _execute_question(
        "List service health events.",
        scope=Scope({"subscription": [SUB_A]}),
        context=_context(provider),
        principal=_principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
        hint_tool=HEALTH_EVENTS_LIST,
        hint_arguments={"subscription": SUB_A},
    )
    assert provider.calls == [SUB_A]
    assert result.tool_results[0]["status"] == STATUS_OK
    assert result.tool_results[0]["data"]["events"][0]["status"] == "Active"


@pytest.mark.parametrize(
    ("principal", "scope", "specialist", "arguments"),
    [
        (None, Scope({"subscription": [SUB_A]}), "incident", {"subscription": SUB_A}),
        (
            _principal(),
            Scope({"subscription": [SUB_A]}),
            "incident",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader", Scope({"subscription": [SUB_B]}))),
            Scope({"subscription": [SUB_A]}),
            "incident",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A], "business_service": ["restricted"]}),
            "incident",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
            Scope({"subscription": [SUB_A]}),
            "incident",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "patch",
            {"subscription": SUB_A},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "incident",
            {"subscription": SUB_B},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "incident",
            {"subscription": SUB_A, "filter": "anything"},
        ),
    ],
)
def test_health_events_deny_before_provider(principal, scope, specialist, arguments):
    provider = HealthEventsProvider()
    result = execute_azure_tool(
        tool=HEALTH_EVENTS_LIST,
        arguments=arguments,
        scope=scope,
        specialist_id=specialist,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0
    assert provider.calls == []


@pytest.mark.parametrize(
    ("affected", "valid"),
    [
        ([SUB_A, SUB_B], True),
        ([f"/subscriptions/{SUB_A}"], True),
        ([SUB_B], False),
        ([], False),
        ("not-list", False),
    ],
)
def test_health_events_client_checks_attribution_and_hides_other_subscriptions(
    monkeypatch, affected, valid
):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "status": 200,
                                    "results": {
                                        "events": [
                                            {
                                                "affectedSubscriptions": affected,
                                                "title": "Maintenance",
                                                "affectedServices": ["Compute"],
                                                "affectedRegions": ["not projected"],
                                            }
                                        ]
                                    },
                                }
                            ),
                        }
                    ]
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    if not valid:
        with pytest.raises(AzureMcpProtocolError, match="outside"):
            client.health_events_list(SUB_A, timeout_seconds=5)
    else:
        events = client.health_events_list(SUB_A, timeout_seconds=5)
        assert events[0]["title"] == "Maintenance"
        assert "affectedSubscriptions" not in events[0]
        assert "affectedRegions" not in events[0]
    assert seen[0]["params"] == {
        "name": "resourcehealth_health-events_list",
        "arguments": {"subscription": SUB_A},
    }


ACTIVITY_ARGS = {"subscription": SUB_A, "resourceId": RESOURCE_ID, "hours": 24}


class ActivityProvider(GroupProvider):
    def activity_log_list(self, arguments, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append(arguments)
        return [{"resourceId": RESOURCE_ID, "subscriptionId": SUB_A}]


def test_activity_log_runs_through_canonical_hint():
    provider = ActivityProvider()
    result = _execute_question(
        "Show activity logs.",
        scope=Scope({"subscription": [SUB_A]}),
        context=_context(provider),
        principal=_principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
        hint_tool=ACTIVITY_LOG_LIST,
        hint_arguments=ACTIVITY_ARGS,
    )
    assert provider.calls == [ACTIVITY_ARGS]
    assert result.tool_results[0]["status"] == STATUS_OK
    assert result.tool_results[0]["data"]["possiblyTruncated"] is False


@pytest.mark.parametrize(
    ("principal", "scope", "specialist", "arguments"),
    [
        (None, Scope({"subscription": [SUB_A]}), "network", ACTIVITY_ARGS),
        (_principal(), Scope({"subscription": [SUB_A]}), "network", ACTIVITY_ARGS),
        (
            _principal(Grant("reader", Scope({"subscription": [SUB_B]}))),
            Scope({"subscription": [SUB_A]}),
            "network",
            ACTIVITY_ARGS,
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A], "business_service": ["restricted"]}),
            "network",
            ACTIVITY_ARGS,
        ),
        (
            _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
            Scope({"subscription": [SUB_A]}),
            "network",
            ACTIVITY_ARGS,
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "patch",
            ACTIVITY_ARGS,
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "network",
            {**ACTIVITY_ARGS, "resourceId": RESOURCE_ID.replace(SUB_A, SUB_B)},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "network",
            {**ACTIVITY_ARGS, "hours": 721},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "network",
            {**ACTIVITY_ARGS, "hours": True},
        ),
    ],
)
def test_activity_log_denies_before_provider(principal, scope, specialist, arguments):
    provider = ActivityProvider()
    result = execute_azure_tool(
        tool=ACTIVITY_LOG_LIST,
        arguments=arguments,
        scope=scope,
        specialist_id=specialist,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0
    assert provider.calls == []


@pytest.mark.parametrize(
    ("resource", "subscription", "valid"),
    [
        (RESOURCE_ID, SUB_A, True),
        (RESOURCE_ID.replace(SUB_A, SUB_B), SUB_A, False),
        (RESOURCE_ID, SUB_B, False),
        (RESOURCE_ID + "other", SUB_A, False),
    ],
)
def test_activity_client_checks_exact_resource_and_subscription(
    monkeypatch, resource, subscription, valid
):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "status": 200,
                                    "results": {
                                        "activityLogs": [
                                            {
                                                "resourceId": resource,
                                                "subscriptionId": subscription,
                                                "operationName": {
                                                    "value": "write",
                                                    "localizedValue": "Write",
                                                },
                                                "properties": {"not": "projected"},
                                            }
                                        ]
                                    },
                                }
                            ),
                        }
                    ]
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    if not valid:
        with pytest.raises(AzureMcpProtocolError, match="outside"):
            client.activity_log_list(ACTIVITY_ARGS, timeout_seconds=5)
    else:
        result = client.activity_log_list(ACTIVITY_ARGS, timeout_seconds=5)
        assert result[0]["operationName"]["value"] == "write"
        assert "properties" not in result[0]
    assert seen[0]["params"] == {
        "name": "monitor_activitylog_list",
        "arguments": {
            "subscription": SUB_A,
            "resource-group": "rg",
            "resource-name": "vm",
            "resource-type": "Microsoft.Compute/virtualMachines",
            "hours": 24,
            "top": 25,
        },
    }


class GuideProvider(GroupProvider):
    def service_guide(self, service, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append(service)
        return ["Public Azure guidance"]


def test_public_service_guide_allows_authorized_business_service_scope():
    provider = GuideProvider()
    scope = Scope({"business_service": ["payments"]})
    result = _execute_question(
        "Show VM design guidance.",
        scope=scope,
        context=_context(provider),
        principal=_principal(Grant("reader", scope)),
        hint_tool=SERVICE_GUIDE,
        hint_arguments={"service": "virtual-machines"},
    )
    assert provider.calls == ["virtual-machines"]
    assert result.tool_results[0]["status"] == STATUS_OK
    assert result.tool_results[0]["data"]["guidance"] == ["Public Azure guidance"]


@pytest.mark.parametrize(
    ("principal", "scope", "specialist", "arguments"),
    [
        (None, Scope({"business_service": ["payments"]}), "network", {"service": "vm"}),
        (
            _principal(),
            Scope({"business_service": ["payments"]}),
            "network",
            {"service": "vm"},
        ),
        (
            _principal(Grant("reader", Scope({"business_service": ["other"]}))),
            Scope({"business_service": ["payments"]}),
            "network",
            {"service": "vm"},
        ),
        (
            _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
            Scope({"business_service": ["payments"]}),
            "network",
            {"service": "vm"},
        ),
        (
            _principal(Grant("reader")),
            Scope({"business_service": ["payments"]}),
            "patch",
            {"service": "vm"},
        ),
        (
            _principal(Grant("reader")),
            Scope({"business_service": ["payments"]}),
            "network",
            {"service": "../vm"},
        ),
        (
            _principal(Grant("reader")),
            Scope({"business_service": ["payments"]}),
            "network",
            {"service": "vm", "extra": "x"},
        ),
    ],
)
def test_service_guide_denies_before_provider(principal, scope, specialist, arguments):
    provider = GuideProvider()
    result = execute_azure_tool(
        tool=SERVICE_GUIDE,
        arguments=arguments,
        scope=scope,
        specialist_id=specialist,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0
    assert provider.calls == []


def test_service_guide_client_uses_only_service_name(monkeypatch):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {"status": 200, "results": ["Public guidance"]}
                            ),
                        }
                    ]
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    assert client.service_guide("virtual-machines", timeout_seconds=5) == [
        "Public guidance"
    ]
    assert seen[0]["params"] == {
        "name": "wellarchitectedframework_serviceguide_get",
        "arguments": {"service": "virtual-machines"},
    }


DEPLOYMENT_ARGS = {
    "subscription": SUB_A,
    "resource-group": "rg",
    "deployment-name": "release",
}


class ArmProvider(GroupProvider):
    def deployment_status(self, arguments, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append(arguments)
        return {"name": arguments["deployment-name"], "provisioningState": "Succeeded"}

    def cost_summary(self, subscription, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append(subscription)
        return ([{"preTaxCost": 1.0, "currency": "USD"}], False)


@pytest.mark.parametrize(
    ("tool", "arguments", "expected_key"),
    [
        (DEPLOYMENT_STATUS, DEPLOYMENT_ARGS, "deployment"),
        (COST_SUMMARY, {"subscription": SUB_A}, "totals"),
    ],
)
def test_arm_operations_run_through_canonical_hint(tool, arguments, expected_key):
    provider = ArmProvider()
    result = _execute_question(
        "Show Azure status.",
        scope=Scope({"subscription": [SUB_A]}),
        context=_context(provider),
        principal=_principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
        hint_tool=tool,
        hint_arguments=arguments,
    )
    assert provider.calls
    assert result.tool_results[0]["status"] == STATUS_OK
    assert expected_key in result.tool_results[0]["data"]


@pytest.mark.parametrize(
    ("tool", "arguments", "specialist"),
    [
        (DEPLOYMENT_STATUS, DEPLOYMENT_ARGS, "change"),
        (COST_SUMMARY, {"subscription": SUB_A}, "finops"),
    ],
)
@pytest.mark.parametrize(
    ("principal", "scope"),
    [
        (None, Scope({"subscription": [SUB_A]})),
        (_principal(), Scope({"subscription": [SUB_A]})),
        (
            _principal(Grant("reader", Scope({"subscription": [SUB_B]}))),
            Scope({"subscription": [SUB_A]}),
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A], "business_service": ["restricted"]}),
        ),
        (
            _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
            Scope({"subscription": [SUB_A]}),
        ),
    ],
)
def test_arm_operations_deny_before_provider(
    tool, arguments, specialist, principal, scope
):
    provider = ArmProvider()
    result = execute_azure_tool(
        tool=tool,
        arguments=arguments,
        scope=scope,
        specialist_id=specialist,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0
    assert provider.calls == []


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        (DEPLOYMENT_STATUS, {**DEPLOYMENT_ARGS, "subscription": SUB_B}),
        (DEPLOYMENT_STATUS, {**DEPLOYMENT_ARGS, "deployment-name": "../other"}),
        (COST_SUMMARY, {"subscription": SUB_B}),
        (COST_SUMMARY, {"subscription": SUB_A, "scope": "/"}),
    ],
)
def test_arm_operations_reject_bad_scope_or_extra_arguments(tool, arguments):
    provider = ArmProvider()
    result = execute_azure_tool(
        tool=tool,
        arguments=arguments,
        scope=Scope({"subscription": [SUB_A]}),
        specialist_id="change" if tool == DEPLOYMENT_STATUS else "finops",
        principal=_principal(Grant("reader")),
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0


@pytest.mark.parametrize("foreign", [False, True])
def test_deployment_client_checks_identity_and_hides_parameters(monkeypatch, foreign):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        subscription = SUB_B if foreign else SUB_A
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "resultType": "complete",
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "id": f"/subscriptions/{subscription}/resourceGroups/rg/providers/Microsoft.Resources/deployments/release",
                                    "name": "release",
                                    "type": "Microsoft.Resources/deployments",
                                    "properties": {
                                        "provisioningState": "Succeeded",
                                        "parameters": {"secret": "not projected"},
                                    },
                                }
                            ),
                        }
                    ],
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    if foreign:
        with pytest.raises(AzureMcpProtocolError, match="out-of-scope"):
            client.deployment_status(DEPLOYMENT_ARGS, timeout_seconds=5)
    else:
        result = client.deployment_status(DEPLOYMENT_ARGS, timeout_seconds=5)
        assert result["provisioningState"] == "Succeeded"
        assert "parameters" not in result
    assert seen[0]["params"] == {
        "name": "arm_get_deployment_status",
        "arguments": {
            "request": {
                "subscriptionId": SUB_A,
                "resourceGroupName": "rg",
                "deploymentName": "release",
            }
        },
    }


@pytest.mark.parametrize(
    ("subscription", "amount", "currency", "result_type", "valid"),
    [
        (SUB_A, 1.0, "USD", "complete", True),
        (SUB_B, 1.0, "USD", "complete", False),
        (SUB_A, float("nan"), "USD", "complete", False),
        (SUB_A, True, "USD", "complete", False),
        (SUB_A, 1.0, "NOT_A_CURRENCY", "complete", False),
        (SUB_A, 1.0, "USD", "error", False),
    ],
)
def test_cost_client_checks_scope_columns_values_and_result_type(
    monkeypatch, subscription, amount, currency, result_type, valid
):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "resultType": result_type,
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "id": f"subscriptions/{subscription}/providers/Microsoft.CostManagement/query/one",
                                    "type": "Microsoft.CostManagement/query",
                                    "properties": {
                                        "columns": [
                                            {"name": "PreTaxCost", "type": "Number"},
                                            {"name": "Currency", "type": "String"},
                                        ],
                                        "rows": [[amount, currency]],
                                        "nextLink": None,
                                    },
                                }
                            ),
                        }
                    ],
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    if not valid:
        with pytest.raises(AzureMcpProtocolError):
            client.cost_summary(SUB_A, timeout_seconds=5)
    else:
        totals, truncated = client.cost_summary(SUB_A, timeout_seconds=5)
        assert totals == [{"preTaxCost": 1.0, "currency": "USD"}]
        assert truncated is False
    assert seen[0]["params"] == {
        "name": "arm_query_costs",
        "arguments": {
            "scope": f"/subscriptions/{SUB_A}",
            "timeframe": "MonthToDate",
            "granularity": "None",
            "metric": "PreTaxCost",
        },
    }


class SubscriptionProvider(GroupProvider):
    def subscription_list(self, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append("list")
        return [
            {
                "subscriptionId": SUB_A,
                "displayName": "Production",
                "state": "Enabled",
                "isDefault": True,
            }
        ]


def test_subscription_list_requires_unrestricted_request_and_grant():
    provider = SubscriptionProvider()
    result = _execute_question(
        "List subscriptions.",
        scope=Scope.unrestricted(),
        context=_context(provider),
        principal=_principal(Grant("reader")),
        hint_tool=SUBSCRIPTION_LIST,
        hint_arguments={},
    )
    assert provider.calls == ["list"]
    assert result.tool_results[0]["status"] == STATUS_OK


@pytest.mark.parametrize(
    ("principal", "scope", "specialist", "arguments"),
    [
        (None, Scope.unrestricted(), "network", {}),
        (_principal(), Scope.unrestricted(), "network", {}),
        (
            _principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
            Scope.unrestricted(),
            "network",
            {},
        ),
        (
            _principal(Grant("reader")),
            Scope({"subscription": [SUB_A]}),
            "network",
            {},
        ),
        (
            _principal(Grant("reader")),
            Scope({"business_service": ["restricted"]}),
            "network",
            {},
        ),
        (
            _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
            Scope.unrestricted(),
            "network",
            {},
        ),
        (_principal(Grant("reader")), Scope.unrestricted(), "executive_summary", {}),
        (
            _principal(Grant("reader")),
            Scope.unrestricted(),
            "network",
            {"tenant": "other"},
        ),
    ],
)
def test_subscription_list_denies_before_provider(
    principal, scope, specialist, arguments
):
    provider = SubscriptionProvider()
    result = execute_azure_tool(
        tool=SUBSCRIPTION_LIST,
        arguments=arguments,
        scope=scope,
        specialist_id=specialist,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0
    assert provider.calls == []


def test_subscription_client_projects_safe_fields(monkeypatch):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "status": 200,
                                    "results": {
                                        "subscriptions": [
                                            {
                                                "subscriptionId": SUB_A,
                                                "displayName": "Production",
                                                "state": "Enabled",
                                                "isDefault": True,
                                                "tenantId": SUB_B,
                                            }
                                        ]
                                    },
                                }
                            ),
                        }
                    ]
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    result = client.subscription_list(timeout_seconds=5)
    assert result[0]["subscriptionId"] == SUB_A
    assert "tenantId" not in result[0]
    assert seen[0]["params"] == {"name": "subscription_list", "arguments": {}}


class UnrestrictedProvider(GroupProvider):
    def resource_graph_query(self, query, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append(query)
        return ([{"name": "resource"}], 1, False)

    def policy_assignment_list(self, subscription, *, timeout_seconds):
        assert timeout_seconds > 0
        self.calls.append(subscription)
        return [
            {
                "name": "policy",
                "scope": "/providers/Microsoft.Management/managementGroups/parent",
            }
        ]


@pytest.mark.parametrize(
    ("tool", "arguments", "key"),
    [
        (RESOURCE_GRAPH_QUERY, {"query": "Resources | limit 1"}, "rows"),
        (POLICY_ASSIGNMENT_LIST, {"subscription": SUB_A}, "assignments"),
    ],
)
def test_unrestricted_operations_run_through_canonical_hint(tool, arguments, key):
    provider = UnrestrictedProvider()
    result = _execute_question(
        "Show Azure evidence.",
        scope=Scope.unrestricted(),
        context=_context(provider),
        principal=_principal(Grant("reader")),
        hint_tool=tool,
        hint_arguments=arguments,
    )
    assert provider.calls
    assert result.tool_results[0]["status"] == STATUS_OK
    assert result.tool_results[0]["data"][key]


@pytest.mark.parametrize(
    ("tool", "arguments", "specialist"),
    [
        (RESOURCE_GRAPH_QUERY, {"query": "Resources | limit 1"}, "network"),
        (POLICY_ASSIGNMENT_LIST, {"subscription": SUB_A}, "governance"),
    ],
)
@pytest.mark.parametrize(
    ("principal", "scope"),
    [
        (None, Scope.unrestricted()),
        (_principal(), Scope.unrestricted()),
        (
            _principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
            Scope.unrestricted(),
        ),
        (_principal(Grant("reader")), Scope({"subscription": [SUB_A]})),
        (_principal(Grant("reader")), Scope({"business_service": ["restricted"]})),
        (
            _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
            Scope.unrestricted(),
        ),
    ],
)
def test_unrestricted_operations_deny_before_provider(
    tool, arguments, specialist, principal, scope
):
    provider = UnrestrictedProvider()
    result = execute_azure_tool(
        tool=tool,
        arguments=arguments,
        scope=scope,
        specialist_id=specialist,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0


@pytest.mark.parametrize(
    ("arguments", "specialist"),
    [
        ({"query": "Resources", "options": {"$top": 1000}}, "network"),
        ({"query": ""}, "network"),
        ({"query": "x" * 4097}, "network"),
    ],
)
def test_graph_rejects_unbounded_or_invalid_query(arguments, specialist):
    provider = UnrestrictedProvider()
    result = execute_azure_tool(
        tool=RESOURCE_GRAPH_QUERY,
        arguments=arguments,
        scope=Scope.unrestricted(),
        specialist_id=specialist,
        principal=_principal(Grant("reader")),
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0


def test_graph_client_bounds_rows_and_preserves_provider_truncation(monkeypatch):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "resultType": "complete",
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "isSuccessful": True,
                                    "executedQuery": "Resources | limit 1",
                                    "rowCount": 1,
                                    "totalRecords": 2,
                                    "resultTruncated": True,
                                    "results": {
                                        "data": [{"name": "resource"}],
                                        "facets": [],
                                    },
                                }
                            ),
                        }
                    ],
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    rows, total, truncated = client.resource_graph_query(
        "Resources | limit 1", timeout_seconds=5
    )
    assert rows == [{"name": "resource"}]
    assert total == 2 and truncated is True
    assert seen[0]["params"] == {
        "name": "arm_execute_query",
        "arguments": {"query": "Resources | limit 1", "options": {"$top": 25}},
    }


@pytest.mark.parametrize("valid", [False, True])
def test_policy_client_validates_inherited_assignment_and_hides_parameters(
    monkeypatch, valid
):
    seen = []
    scope = "/providers/Microsoft.Management/managementGroups/parent"

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "status": 200,
                                    "results": {
                                        "assignments": [
                                            {
                                                "scope": scope,
                                                "name": "policy",
                                                "id": scope
                                                + "/providers/Microsoft.Authorization/policyAssignments/"
                                                + ("policy" if valid else "other"),
                                                "displayName": "Policy",
                                                "parameters": {
                                                    "secret": "not projected"
                                                },
                                            }
                                        ]
                                    },
                                }
                            ),
                        }
                    ]
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test-token")
        ),
    )
    if not valid:
        with pytest.raises(AzureMcpProtocolError, match="malformed"):
            client.policy_assignment_list(SUB_A, timeout_seconds=5)
    else:
        results = client.policy_assignment_list(SUB_A, timeout_seconds=5)
        assert results[0]["scope"] == scope
        assert "parameters" not in results[0]
    assert seen[0]["params"] == {
        "name": "policy_assignment_list",
        "arguments": {"subscription": SUB_A, "scope": f"/subscriptions/{SUB_A}"},
    }


@pytest.mark.parametrize(
    ("tool", "name_key", "group_key", "result_key"),
    [
        (WEBAPP_GET, "app", "resourceGroup", "Webapps"),
        (FUNCTIONAPP_GET, "function-app", "resourceGroupName", "functionApps"),
    ],
)
@pytest.mark.parametrize(
    "response", ["matching", "other-name", "other-group", "multiple"]
)
def test_app_lookup_validates_and_projects_pinned_result(
    monkeypatch, tool, name_key, group_key, result_key, response
):
    seen = []
    item = {
        "name": "other" if response == "other-name" else "myapp",
        group_key: "other" if response == "other-group" else "rg",
        "location": "westus",
        "tags": {"private": "not projected"},
        "hostNames": ["not projected"],
    }

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "status": 200,
                                    "results": {
                                        result_key: [item, item]
                                        if response == "multiple"
                                        else [item]
                                    },
                                }
                            ),
                        }
                    ]
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test")
        ),
    )
    args = {"subscription": SUB_A, "resource-group": "rg", name_key: "myapp"}
    if response == "matching":
        apps = client.app_get(tool, args, timeout_seconds=5)
        assert apps == [{"name": "myapp", group_key: "rg", "location": "westus"}]
    else:
        with pytest.raises(AzureMcpProtocolError):
            client.app_get(tool, args, timeout_seconds=5)
    assert seen[0]["params"]["arguments"] == args


class RemainingProvider(GroupProvider):
    def app_get(self, tool, arguments, *, timeout_seconds):
        self.calls.append(tool)
        return [{"name": arguments["app" if tool == WEBAPP_GET else "function-app"]}]

    def resource_log_query(self, arguments, *, timeout_seconds):
        self.calls.append(arguments["query"])
        return [{"message": str(index)} for index in range(26)]


LOG_ARGS = {
    "subscription": SUB_A,
    "resourceId": f"/subscriptions/{SUB_A}/resourceGroups/rg/providers/Microsoft.OperationalInsights/workspaces/logs",
    "query": "recent",
    "table": "AzureActivity",
    "hours": 24,
}


@pytest.mark.parametrize(
    ("tool", "arguments", "key"),
    [
        (
            WEBAPP_GET,
            {"subscription": SUB_A, "resource-group": "rg", "app": "myapp"},
            "apps",
        ),
        (
            FUNCTIONAPP_GET,
            {"subscription": SUB_A, "resource-group": "rg", "function-app": "myapp"},
            "apps",
        ),
        (RESOURCE_LOG_QUERY, LOG_ARGS, "logs"),
    ],
)
def test_remaining_operations_run_through_canonical_hint(tool, arguments, key):
    provider = RemainingProvider()
    result = _execute_question(
        "Show Azure evidence.",
        scope=Scope.unrestricted(),
        context=_context(provider),
        principal=_principal(Grant("reader")),
        hint_tool=tool,
        hint_arguments=arguments,
    )
    assert result.tool_results[0]["status"] == STATUS_OK
    assert result.tool_results[0]["data"][key]
    if tool == RESOURCE_LOG_QUERY:
        assert len(result.tool_results[0]["data"][key]) == 25
        assert result.tool_results[0]["data"]["truncated"] is True


@pytest.mark.parametrize(
    ("tool", "arguments", "specialist"),
    [
        (
            WEBAPP_GET,
            {"subscription": SUB_A, "resource-group": "rg", "app": "myapp"},
            "patch",
        ),
        (
            FUNCTIONAPP_GET,
            {"subscription": SUB_A, "resource-group": "rg", "function-app": "myapp"},
            "patch",
        ),
        (RESOURCE_LOG_QUERY, LOG_ARGS, "incident"),
    ],
)
@pytest.mark.parametrize(
    "principal",
    [
        None,
        _principal(),
        _principal(Grant("reader", mcp_specialist_id="ontology_curator")),
    ],
)
def test_remaining_operations_deny_missing_grants_and_foreign_specialists(
    tool, arguments, specialist, principal
):
    provider = RemainingProvider()
    result = execute_azure_tool(
        tool=tool,
        arguments=arguments,
        scope=Scope.unrestricted(),
        specialist_id=specialist,
        principal=principal,
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0


@pytest.mark.parametrize(
    ("arguments", "scope"),
    [
        (LOG_ARGS, Scope({"subscription": [SUB_A]})),
        (LOG_ARGS, Scope({"business_service": ["restricted"]})),
        (
            {**LOG_ARGS, "resourceId": LOG_ARGS["resourceId"].replace(SUB_A, SUB_B)},
            Scope.unrestricted(),
        ),
        ({**LOG_ARGS, "table": "AzureActivity | union *"}, Scope.unrestricted()),
        ({**LOG_ARGS, "query": "AzureActivity | limit 1000"}, Scope.unrestricted()),
        ({**LOG_ARGS, "hours": True}, Scope.unrestricted()),
    ],
)
def test_log_query_rejects_narrow_scope_and_unsafe_input_before_provider(
    arguments, scope
):
    provider = RemainingProvider()
    result = execute_azure_tool(
        tool=RESOURCE_LOG_QUERY,
        arguments=arguments,
        scope=scope,
        specialist_id="incident",
        principal=_principal(Grant("reader")),
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0


def test_log_query_rejects_narrow_grant_before_provider():
    provider = RemainingProvider()
    result = execute_azure_tool(
        tool=RESOURCE_LOG_QUERY,
        arguments=LOG_ARGS,
        scope=Scope.unrestricted(),
        specialist_id="incident",
        principal=_principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        (WEBAPP_GET, {"subscription": SUB_A, "resource-group": "rg", "app": "myapp"}),
        (
            FUNCTIONAPP_GET,
            {"subscription": SUB_A, "resource-group": "rg", "function-app": "myapp"},
        ),
    ],
)
def test_app_lookup_allows_matching_subscription_grant(tool, arguments):
    provider = RemainingProvider()
    result = execute_azure_tool(
        tool=tool,
        arguments=arguments,
        scope=Scope({"subscription": [SUB_A]}),
        specialist_id="patch",
        principal=_principal(Grant("reader", Scope({"subscription": [SUB_A]}))),
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_OK
    assert provider.resolutions == 1


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        (WEBAPP_GET, {"subscription": SUB_A, "resource-group": "rg", "app": "myapp"}),
        (
            FUNCTIONAPP_GET,
            {"subscription": SUB_A, "resource-group": "rg", "function-app": "myapp"},
        ),
    ],
)
def test_app_lookup_rejects_foreign_subscription_before_provider(tool, arguments):
    provider = RemainingProvider()
    result = execute_azure_tool(
        tool=tool,
        arguments=arguments,
        scope=Scope({"subscription": [SUB_B]}),
        specialist_id="patch",
        principal=_principal(Grant("reader")),
        principal_subject="user",
        context=_context(provider),
        timeout_seconds=5,
    )
    assert result.status == STATUS_DENIED
    assert provider.resolutions == 0


def test_log_client_constructs_bounded_query_even_for_table_containing_limit(
    monkeypatch,
):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {"status": 200, "results": [{"Level": "ERROR"}]}
                            ),
                        }
                    ]
                },
            },
        )

    client_factory = httpx.Client
    monkeypatch.setattr(
        "operations.azure_mcp.httpx.Client",
        lambda **kwargs: client_factory(
            transport=httpx.MockTransport(handle), **kwargs
        ),
    )
    client = AzureMcpClient(
        url="https://example.test/azure-mcp",
        audience=AUDIENCE,
        credential=SimpleNamespace(
            get_token=lambda _scope: SimpleNamespace(token="test")
        ),
    )
    rows = client.resource_log_query(
        {**LOG_ARGS, "query": "errors", "table": "LimitEvents"}, timeout_seconds=5
    )
    assert rows == [{"Level": "ERROR"}]
    arguments = seen[0]["params"]["arguments"]
    assert (
        arguments["query"]
        == 'LimitEvents\n| where Level == "ERROR"\n| order by TimeGenerated desc\n| limit 26'
    )
    assert arguments["limit"] == 26
