"""MCP authorization events must not expose caller-controlled data."""

from __future__ import annotations

import json
import logging
import logging.config
from types import SimpleNamespace

import pytest

from api.scope import Scope
from operations.mcp_server import MCPServer


@pytest.fixture
def dispatch():
    server = MCPServer()
    common = {
        "context": SimpleNamespace(provider_runtime=None, resolve_provider=lambda name: None),
        "principal": SimpleNamespace(subject="PRIVATE_SUBJECT"),
        "scope": Scope({"subscription": ["PRIVATE_SCOPE"]}),
        "correlation_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        "specialist_id": "inventory_data_health",
    }

    def call(method, params, **overrides):
        return server.handle(
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            **(common | overrides),
        )

    return server, call


def test_authorization_events_preserve_results_and_redact_input(dispatch, caplog):
    server, call = dispatch
    with caplog.at_level(logging.INFO):
        listed = call("tools/list", {})
        allowed = call("tools/call", {
            "name": "inventory_resources", "arguments": {"resource_type": "PRIVATE_ARGUMENT"},
        })
        denied = call("tools/call", {"name": "network_topology", "arguments": {}})
        unknown = call("tools/call", {"name": "PRIVATE_TOOL\nforged", "arguments": {}})
        invalid = call("tools/call", {
            "name": "inventory_resources", "arguments": {"resource_type": None},
        })
        missing = call("tools/call", {"name": "risk_context", "arguments": {}}, specialist_id=None)

    assert listed["result"]["tools"]
    output = allowed["result"]["structuredContent"]
    assert output["status"] == "unavailable"
    assert json.loads(allowed["result"]["content"][0]["text"]) == output
    assert "mcp_correlation_id" not in output
    assert denied["result"]["isError"] and unknown["result"]["isError"]
    assert invalid["result"]["content"][0]["text"] == "Invalid tool arguments"
    assert not missing["result"]["isError"]
    assert json.loads(missing["result"]["content"][0]["text"])["status"] == "empty"
    assert server.calls == 1
    events = [r.getMessage() for r in caplog.records if "mcp_authorization " in r.getMessage()]
    assert len(events) == 6
    assert "operation=tools/list" in events[0]
    assert "tool=inventory_resources decision=allowed status=unavailable" in events[1]
    assert "tool=network_topology decision=denied status=unauthorized" in events[2]
    assert "tool=unknown decision=denied status=unauthorized" in events[3]
    assert "decision=not_evaluated status=invalid_arguments" in events[4]
    assert "decision=allowed status=missing_arguments" in events[5]
    assert all("correlation_id=aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee" in e for e in events)
    assert not any("PRIVATE_" in r.getMessage() for r in caplog.records)
    assert not any("actor_sha256" in e for e in events)


def test_incident_scenario_restriction_logged_as_denial(dispatch, caplog):
    server, call = dispatch
    with caplog.at_level(logging.INFO):
        result = call(
            "tools/call",
            {"name": "incidents", "arguments": {"scenario": "alert_delivery_coverage"}},
            specialist_id=None,
        )
    assert result["result"]["isError"] is True
    assert result["result"]["content"][0]["text"] == "Unknown or unauthorized tool"
    assert server.calls == 0
    assert "tool=incidents decision=denied status=unauthorized" in caplog.text


@pytest.mark.parametrize("status", ["partial", "denied"])
def test_authorized_incident_scenario_preserves_execution_result(dispatch, caplog, monkeypatch, status):
    from operations import tools

    calls = []

    def fake_call(name, args, **kwargs):
        calls.append((name, args))
        return tools.ToolResult(status=status)

    monkeypatch.setattr(tools, "call_tool", fake_call)
    server, call = dispatch
    with caplog.at_level(logging.INFO):
        result = call(
            "tools/call",
            {"name": "incidents", "arguments": {"scenario": "alert_delivery_coverage"}},
            specialist_id="resource_health_observability",
        )
    assert calls == [("incidents", {"scenario": "alert_delivery_coverage"})]
    assert server.calls == 1
    assert result["result"]["structuredContent"]["status"] == status
    assert result["result"]["isError"] == (status == "denied")
    assert f"decision=allowed status={status}" in caplog.text


@pytest.mark.parametrize("correlation,logged", [
    ("incident-1234", "incident-1234"),
    ("a_" * 64, "a_" * 64),
    ("short", "unknown"),
    ("x" * 129, "unknown"),
])
def test_authorization_events_keep_the_correlation_id_the_api_accepts(
    dispatch, caplog, correlation, logged
):
    from api.app import _CORRELATION_ID

    assert bool(_CORRELATION_ID.fullmatch(correlation)) == (logged != "unknown")
    _, call = dispatch
    with caplog.at_level(logging.INFO):
        call("tools/call", {"name": "network_topology", "arguments": {}}, correlation_id=correlation)
    assert f"correlation_id={logged} " in caplog.text


def test_untrusted_event_fields_and_budget_are_bounded(dispatch, caplog, monkeypatch):
    import operations.mcp_server as mcp

    server, call = dispatch
    monkeypatch.setattr(mcp, "MAX_CALLS", 0)
    with caplog.at_level(logging.INFO):
        result = call(
            "tools/call", {"name": "PRIVATE_TOOL\nforged", "arguments": {}},
            specialist_id="PRIVATE_SPECIALIST\nforged",
            correlation_id="PRIVATE_CORRELATION\nforged",
        )
    assert result["result"]["isError"] is True
    assert server.calls == 0
    assert "correlation_id=unknown" in caplog.text
    assert "specialist=unknown" in caplog.text
    assert "tool=unknown decision=not_evaluated status=budget_exhausted" in caplog.text
    assert "PRIVATE_" not in caplog.text


def test_authorization_logger_is_enabled_by_uvicorn_production_config():
    import os
    import subprocess
    import sys
    from pathlib import Path

    script = """
import logging.config
from uvicorn.config import LOGGING_CONFIG
from operations.mcp_server import LOGGER
logging.config.dictConfig(LOGGING_CONFIG)
LOGGER.info("mcp_authorization test")
"""
    env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, env=env, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "mcp_authorization test" in result.stderr


def test_http_response_header_correlates_without_changing_content(tmp_path, caplog):
    from fastapi.testclient import TestClient

    from api.app import create_app
    from api.auth import StaticTokenAuthenticator
    from api.dependencies import ApiContext
    from api.rbac import Authorizer, Grant, Principal
    from api.telemetry import ApiTelemetry
    from onboarding.service import SubscriptionOnboardingService

    token = "synthetic-token-for-mcp-test-only"
    correlation = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    grant = Grant(
        role="reader", scope=Scope({"subscription": ["PRIVATE_SCOPE"]}),
        mcp_specialist_id="inventory_data_health",
    )
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "registry"),
        authenticator=StaticTokenAuthenticator({
            token: Principal("PRIVATE_SUBJECT", grants=(grant,))
        }),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
    )
    with (
        TestClient(create_app(context), raise_server_exceptions=False) as client,
        caplog.at_level(logging.INFO, logger="uvicorn.error.aiops.mcp"),
    ):
        response = client.post(
            "/api/v1/mcp",
            headers={"Authorization": f"Bearer {token}", "X-Correlation-ID": correlation},
            json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "inventory_resources", "arguments": {}},
            },
        )
    assert response.status_code == 200
    assert response.headers["x-correlation-id"] == correlation
    result = response.json()["result"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    assert "mcp_correlation_id" not in result["structuredContent"]
    events = [r.getMessage() for r in caplog.records if "mcp_authorization " in r.getMessage()]
    assert len(events) == 1
    assert f"correlation_id={correlation}" in events[0]
    assert all(value not in events[0] for value in (token, "PRIVATE_SUBJECT", "PRIVATE_SCOPE"))
