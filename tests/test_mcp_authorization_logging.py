"""MCP authorization diagnostics use production logging without payload data."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import textwrap


def test_authorization_events_are_emitted_by_uvicorn_and_redact_payloads():
    subject = "11111111-2222-4333-8444-555555555555"
    correlation = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    script = textwrap.dedent(
        f"""
        import logging.config
        from types import SimpleNamespace
        from uvicorn.config import LOGGING_CONFIG
        from api.scope import Scope
        from operations.mcp_server import MCPServer

        logging.config.dictConfig(LOGGING_CONFIG)
        principal = SimpleNamespace(subject={subject!r})
        scope = Scope({{"subscription": ["PRIVATE_SCOPE"]}})
        context = SimpleNamespace(provider_runtime=None, resolve_provider=lambda name: None)
        server = MCPServer()
        common = dict(
            context=context, principal=principal, scope=scope,
            correlation_id={correlation!r}, specialist_id="inventory_data_health",
        )
        def dispatch(method, params):
            return server.handle(
                {{"jsonrpc": "2.0", "id": 1, "method": method, "params": params}},
                **common,
            )
        assert dispatch("tools/list", {{}})["result"]["tools"]
        allowed = dispatch("tools/call", {{
            "name": "inventory_resources",
            "arguments": {{"resource_type": "PRIVATE_ARGUMENT"}},
        }})
        assert not allowed["result"]["isError"]
        assert allowed["result"]["structuredContent"]["mcp_correlation_id"] == {correlation!r}
        denied = dispatch("tools/call", {{"name": "network_topology", "arguments": {{}}}})
        assert denied["result"]["isError"]
        unknown = dispatch("tools/call", {{"name": "PRIVATE_UNREVIEWED_TOOL", "arguments": {{}}}})
        assert unknown["result"]["isError"]
        """
    )
    env = {**os.environ, "PYTHONPATH": "src"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    events = [line for line in result.stderr.splitlines() if "mcp_authorization " in line]
    assert len(events) == 4
    expected_actor = hashlib.sha256(subject.encode()).hexdigest()
    assert all(f"actor_sha256={expected_actor}" in line for line in events)
    assert all(f"correlation_id={correlation}" in line for line in events)
    assert all("specialist=inventory_data_health" in line for line in events)
    assert "operation=tools/list" in events[0]
    assert "tool=inventory_resources decision=allowed status=unavailable" in events[1]
    assert "tool=network_topology decision=denied status=unauthorized" in events[2]
    assert "tool=unknown decision=denied status=unauthorized" in events[3]
    for private in (subject, "PRIVATE_SCOPE", "PRIVATE_ARGUMENT", "PRIVATE_UNREVIEWED_TOOL"):
        assert private not in result.stderr


def test_untrusted_audit_fields_are_not_logged(caplog):
    from operations.mcp_server import _audit_authorization

    principal = type("Principal", (), {"subject": "PRIVATE_SUBJECT"})()
    with caplog.at_level("INFO", logger="uvicorn.error.aiops.mcp"):
        _audit_authorization(
            principal=principal,
            correlation_id="PRIVATE_CORRELATION\nforged",
            specialist_id="PRIVATE_SPECIALIST\nforged",
            operation="tools/call",
            tool="PRIVATE_TOOL\nforged",
            decision="denied",
            status="unauthorized",
        )
    assert len(caplog.records) == 1
    assert "correlation_id=unknown" in caplog.text
    assert "specialist=unknown" in caplog.text
    assert "tool=unknown" in caplog.text
    assert "PRIVATE_" not in caplog.text


def test_http_tool_result_correlates_with_authenticated_caller_log(tmp_path, caplog):
    from fastapi.testclient import TestClient

    from api.app import create_app
    from api.auth import StaticTokenAuthenticator
    from api.dependencies import ApiContext
    from api.rbac import Authorizer, Grant, Principal
    from api.scope import Scope
    from api.telemetry import ApiTelemetry
    from onboarding.service import SubscriptionOnboardingService

    subject = "11111111-2222-4333-8444-555555555555"
    correlation = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    token = "synthetic-token-for-mcp-test-only"
    grant = Grant(
        role="reader",
        scope=Scope({"subscription": ["PRIVATE_SCOPE"]}),
        mcp_specialist_id="inventory_data_health",
    )
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "registry"),
        authenticator=StaticTokenAuthenticator({
            token: Principal(subject, grants=(grant,))
        }),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
    )
    headers = {"Authorization": f"Bearer {token}", "X-Correlation-ID": correlation}
    with (
        TestClient(create_app(context), raise_server_exceptions=False) as client,
        caplog.at_level("INFO", logger="uvicorn.error.aiops.mcp"),
    ):
        response = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "inventory_resources", "arguments": {}},
            },
        )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["structuredContent"]["mcp_correlation_id"] == correlation
    assert json.loads(result["content"][0]["text"])["mcp_correlation_id"] == correlation
    assert response.headers["x-correlation-id"] == correlation
    assert f"correlation_id={correlation}" in caplog.text
    assert f"actor_sha256={hashlib.sha256(subject.encode()).hexdigest()}" in caplog.text
    assert "specialist=inventory_data_health" in caplog.text
    assert "tool=inventory_resources decision=allowed" in caplog.text
    for private in (subject, token, "PRIVATE_SCOPE"):
        assert private not in caplog.text
