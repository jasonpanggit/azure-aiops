"""03.8-41: the fabric_iq tools ask the Data Agent only as the MCP request's user."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest
from test_fabric_data_agent_delegation_check import HEADER, _headers
from test_fabric_iq_dedicated_audience import OTHER

from api import runtime as api_runtime
from api.routers import mcp as mcp_router

PATH = "/api/v1/mcp"
TOKEN = "synthetic-private-fabric-token"
_FINDING = {
    "finding_id": "f-1",
    "resource_ids": ["/subscriptions/sub-a/resourceGroups/rg/providers/p/t/n"],
    "citations": [
        {
            "gold_table": "ontology_entities",
            "row_key": "k",
            "as_of": "2026-12-22T07:46:22Z",
            "confidence": 1,
        }
    ],
    "scope_ok": True,
    "summary": "ok",
}

pytest_plugins = ("test_fabric_data_agent_delegation_check",)


@pytest.fixture
def data_agent(app_client, monkeypatch):
    """A real Fabric IQ adapter behind the MCP route, with only the network faked."""
    runtime = SimpleNamespace(
        config=SimpleNamespace(auth=object(), workspace_id="workspace-id"),
        service=SimpleNamespace(
            ontology_query=lambda question, entity, exact: {"answer": entity},
            semantic_version=lambda: "semantic-1",
        ),
    )
    monkeypatch.setattr(
        api_runtime,
        "_fabric_iq_switches",
        lambda _store: api_runtime._FabricIqSwitches(enrichment=True, data_agent=True),
    )
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", "agent-id")
    monkeypatch.setattr(api_runtime, "_fabric_runtime_from_environment", lambda: runtime)
    seen: list[dict[str, object]] = []

    async def remote(**kwargs):
        delegation = kwargs["delegation"]
        seen.append({"delegation": delegation, "token": await delegation.get_fabric_token()})
        return {"content": [{"type": "text", "text": json.dumps(_FINDING)}]}

    monkeypatch.setattr(api_runtime, "query_data_agent", remote)
    adapter = api_runtime._load_fabric_iq_adapter()
    app_client[0].app.state.context.fabric_iq_provider = lambda: adapter
    return seen


def _call(client, headers):
    response = client.post(
        PATH,
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "fabric_iq_topology", "arguments": {"subject": "vm-a"}},
        },
    )
    assert response.status_code == 200
    return response, response.json()["result"]["structuredContent"]


def test_direct_unrestricted_caller_is_asked_under_their_own_delegation(
    app_client, signing_key, exchange, data_agent, caplog, monkeypatch
):
    principals: list[object] = []
    handle = mcp_router._SERVER.handle

    def spy(payload, **kwargs):
        principals.append(kwargs["principal"])
        return handle(payload, **kwargs)

    monkeypatch.setattr(mcp_router._SERVER, "handle", spy)
    headers = _headers(signing_key)

    with caplog.at_level(logging.DEBUG):
        response, result = _call(app_client[0], headers)

    assert result["status"] == "ok"
    assert result["data"]["metadata"]["source"] == "fabric-data-agent"
    assert [call["token"] for call in data_agent] == [TOKEN]
    assert exchange["closed"] == ["identity", "obo"]
    # The delegation is spent once the request ends.
    delegation = data_agent[0]["delegation"]
    assert delegation._delegation._user_assertion is None
    for secret in (TOKEN, headers[HEADER].split()[1], "synthetic-private-client-assertion"):
        assert secret not in response.text
        assert secret not in caplog.text
        assert secret not in repr(principals[0])
        assert secret not in repr(mcp_router._SERVER.audit_entries)


def test_without_an_assertion_the_tool_falls_back_and_nothing_is_exchanged(
    app_client, signing_key, exchange, data_agent
):
    headers = _headers(signing_key)
    del headers[HEADER]

    _, result = _call(app_client[0], headers)

    assert result["data"]["metadata"]["source"] == "onelake-ontology-projection"
    assert data_agent == [] and exchange["calls"] == []


@pytest.mark.parametrize("case", ["restricted", "other-user", "malformed", "gateway"])
def test_unusable_assertion_is_refused_without_an_exchange(
    app_client, signing_key, exchange, data_agent, case, monkeypatch
):
    headers = _headers(signing_key, dedicated={"oid": OTHER} if case == "other-user" else None)
    url = PATH
    if case == "malformed":
        headers[HEADER] = "Bearer not a token"
    elif case == "restricted":
        url = f"{PATH}?environment=prod"
    elif case == "gateway":
        from api.fabric_iq_auth import FabricDelegationNotEligible

        def gateway(*_args, **_kwargs):
            raise FabricDelegationNotEligible("Gateway requests carry no user assertion")

        monkeypatch.setattr("api.fabric_iq_auth._direct_authenticator", gateway)

    response = app_client[0].post(
        url,
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "fabric_iq_topology", "arguments": {"subject": "vm-a"}},
        },
    )

    assert response.json()["result"]["structuredContent"]["status"] == "denied"
    assert data_agent == [] and exchange["calls"] == []
