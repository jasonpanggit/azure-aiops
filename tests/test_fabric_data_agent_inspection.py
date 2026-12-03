from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import yaml

from fabric.data_agent_manager import DataAgentManager
from fabric.deployment_bindings import validate_setup_fabric_targets
from fabric.fabric_client import FabricClient

_WORKSPACE = "11111111-1111-4111-8111-111111111111"
_AGENT = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_OTHER = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_OPERATION = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"


@dataclass
class _Token:
    token: str = "test-token"


class _Credential:
    def get_token(self, *scopes: str) -> _Token:
        return _Token()


def _client(handler) -> FabricClient:
    return FabricClient(
        _Credential(),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _delay: None,
    )


def _part(
    path="Files/Config/draft/stage_config.json", content=b'{"aiInstructions":"private"}'
):
    return {
        "path": path,
        "payloadType": "InlineBase64",
        "payload": base64.b64encode(content).decode("ascii"),
    }


def _item(**overrides):
    return {
        "id": _AGENT,
        "workspaceId": _WORKSPACE,
        "displayName": "AI Ops Data Agent",
        "type": "DataAgent",
        **overrides,
    }


def test_get_definition_reads_the_agent_specific_endpoint_without_mutating() -> None:
    requests = []
    definition = {"parts": [_part()], "format": "json"}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        return httpx.Response(200, request=request, json={"definition": definition})

    result = DataAgentManager(_client(handler), _WORKSPACE).get_definition(
        _AGENT.upper()
    )

    assert result == definition
    assert requests == [
        ("POST", f"/v1/workspaces/{_WORKSPACE}/dataAgents/{_AGENT}/getDefinition")
    ]


@pytest.mark.parametrize("include_location", [True, False])
def test_get_definition_reads_async_result_with_initial_operation_id(
    include_location,
) -> None:
    requests = []
    definition = {"parts": [_part()]}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.method == "POST":
            headers = {"x-ms-operation-id": _OPERATION, "Retry-After": "0"}
            if include_location:
                headers["Location"] = (
                    f"https://api.fabric.microsoft.com/v1/operations/{_OPERATION}"
                )
            return httpx.Response(202, request=request, headers=headers)
        if request.url.path.endswith("/result"):
            return httpx.Response(200, request=request, json={"definition": definition})
        return httpx.Response(200, request=request, json={"status": "Succeeded"})

    result = DataAgentManager(_client(handler), _WORKSPACE).get_definition(_AGENT)

    assert result == definition
    assert requests == [
        ("POST", f"/v1/workspaces/{_WORKSPACE}/dataAgents/{_AGENT}/getDefinition"),
        ("GET", f"/v1/operations/{_OPERATION}"),
        ("GET", f"/v1/operations/{_OPERATION}/result"),
    ]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"definition": None},
        {"definition": {}},
        {"definition": {"parts": []}},
        {"definition": {"parts": [None]}},
        {
            "definition": {
                "parts": [
                    {"path": "", "payloadType": "InlineBase64", "payload": "e30="}
                ]
            }
        },
        {
            "definition": {
                "parts": [
                    {
                        "path": "config.json",
                        "payloadType": "External",
                        "payload": "e30=",
                    }
                ]
            }
        },
        {
            "definition": {
                "parts": [
                    {
                        "path": "config.json",
                        "payloadType": "InlineBase64",
                        "payload": "%%%",
                    }
                ]
            }
        },
        {"definition": {"parts": [_part(), _part()]}},
    ],
)
def test_get_definition_rejects_incomplete_or_ambiguous_responses(payload) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, request=request, json=payload)

    with pytest.raises((TypeError, ValueError), match="definition|part"):
        DataAgentManager(_client(handler), _WORKSPACE).get_definition(_AGENT)


@pytest.mark.parametrize(
    "item_id", ["../other", "", "00000000-0000-0000-0000-000000000000"]
)
def test_get_definition_rejects_invalid_id_before_network(item_id) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, request=request, json={})

    with pytest.raises(ValueError, match="Data Agent"):
        DataAgentManager(_client(handler), _WORKSPACE).get_definition(item_id)
    assert requests == []


def test_get_definition_does_not_confuse_lro_status_with_a_definition() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.method)
        if request.method == "POST":
            return httpx.Response(
                202,
                request=request,
                headers={
                    "Location": f"https://api.fabric.microsoft.com/v1/operations/{_OPERATION}",
                    "Retry-After": "0",
                },
            )
        return httpx.Response(200, request=request, json={"status": "Succeeded"})

    with pytest.raises(RuntimeError, match="result"):
        DataAgentManager(_client(handler), _WORKSPACE).get_definition(_AGENT)
    assert requests == ["POST", "GET"]


@pytest.fixture
def inspector(tmp_path, monkeypatch):
    script = (
        Path(__file__).resolve().parents[1] / "scripts/inspect-fabric-data-agent.py"
    )
    spec = importlib.util.spec_from_file_location("inspect_fabric_data_agent", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    config = tmp_path / "fabric.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "fabric": {
                    "workspace_id": _WORKSPACE,
                    "auth": {
                        "mode": "service_principal",
                        "tenant_id": "test-tenant",
                        "client_id": "test-client",
                    },
                }
            }
        )
    )
    state = {
        "config": config,
        "calls": [],
        "credentials": [],
        "item": _item(),
        "items": [_item()],
        "definition": {"parts": [_part()]},
        "definition_status": 200,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"].append((request.method, request.url.path))
        if request.method == "GET" and request.url.path.endswith("/items"):
            return httpx.Response(200, request=request, json={"value": state["items"]})
        if request.method == "GET" and request.url.path.endswith(f"/items/{_AGENT}"):
            return httpx.Response(200, request=request, json=state["item"])
        if request.method == "POST" and request.url.path.endswith(
            f"/dataAgents/{_AGENT}/getDefinition"
        ):
            return httpx.Response(
                state["definition_status"],
                request=request,
                json={"definition": state["definition"]},
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url.path}")

    def credential(config):
        state["credentials"].append(config)
        return _Credential()

    monkeypatch.delenv("AIOPS_FABRIC_CONFIG", raising=False)
    monkeypatch.delenv("AZURE_TENANT_ID", raising=False)
    monkeypatch.delenv("AIOPS_DEPLOYMENT_TENANT_ID", raising=False)
    monkeypatch.delenv("AZURE_CLIENT_ID", raising=False)
    monkeypatch.delenv("FABRIC_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("FABRIC_LAKEHOUSE_ID", raising=False)
    monkeypatch.setattr(module, "build_credential", credential)
    monkeypatch.setattr(module, "FabricClient", lambda _credential: _client(handler))

    def run(*arguments, include_config=True):
        prefix = ["--fabric-config", str(config)] if include_config else []
        return module.main([*prefix, *arguments])

    return run, state


def test_inspection_requires_an_explicit_config_before_authentication(
    inspector, capsys
) -> None:
    run, state = inspector

    assert run("--item-id", _AGENT, include_config=False) == 1
    assert "AIOPS_FABRIC_CONFIG" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["calls"] == []


def test_inspection_uses_environment_config(inspector, monkeypatch) -> None:
    run, state = inspector
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG", str(state["config"]))

    assert run("--item-id", _AGENT, include_config=False) == 0
    assert state["credentials"][0].tenant_id == "test-tenant"
    assert state["credentials"][0].client_id == "test-client"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AZURE_TENANT_ID", "different-tenant"),
        ("AIOPS_DEPLOYMENT_TENANT_ID", "different-tenant"),
        ("AZURE_CLIENT_ID", "different-client"),
    ],
)
def test_inspection_rejects_conflicting_setup_identity_before_authentication(
    inspector, monkeypatch, capsys, name, value
) -> None:
    run, state = inspector
    monkeypatch.setenv(name, value)

    assert run("--item-id", _AGENT) == 1
    assert name in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["calls"] == []


def test_inspection_accepts_matching_setup_identity(inspector, monkeypatch) -> None:
    run, state = inspector
    monkeypatch.setenv("AZURE_TENANT_ID", "TEST-TENANT")
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", "test-tenant")
    monkeypatch.setenv("AZURE_CLIENT_ID", "TEST-CLIENT")

    assert run("--item-id", _AGENT) == 0
    assert len(state["credentials"]) == 1


def test_inspection_rejects_disagreeing_tenant_bindings(inspector, monkeypatch, capsys) -> None:
    run, state = inspector
    monkeypatch.setenv("AZURE_TENANT_ID", "test-tenant")
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", "different-tenant")

    assert run("--item-id", _AGENT) == 1
    assert "AIOPS_DEPLOYMENT_TENANT_ID" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["calls"] == []


@pytest.mark.parametrize("workspace", [_OTHER, "invalid-workspace"])
def test_inspection_rejects_conflicting_deployment_workspace(
    inspector, monkeypatch, capsys, workspace
) -> None:
    run, state = inspector
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", workspace)

    assert run("--item-id", _AGENT) == 1
    assert "FABRIC_WORKSPACE_ID" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["calls"] == []


def test_inspection_accepts_matching_workspace_without_using_lakehouse(
    inspector, monkeypatch
) -> None:
    run, state = inspector
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", _WORKSPACE)
    monkeypatch.setenv("FABRIC_LAKEHOUSE_ID", "not-used-by-inspection")

    assert run("--item-id", _AGENT) == 0
    assert len(state["credentials"]) == 1


def test_target_binding_accepts_equivalent_uuid_case() -> None:
    validate_setup_fabric_targets(
        _OTHER,
        lakehouse_id=_AGENT,
        env={"FABRIC_WORKSPACE_ID": _OTHER.upper(), "FABRIC_LAKEHOUSE_ID": _AGENT.upper()},
    )


def test_inspection_preserves_managed_identity_with_setup_environment(
    inspector, monkeypatch
) -> None:
    run, state = inspector
    config = yaml.safe_load(state["config"].read_text())
    config["fabric"]["auth"] = {"mode": "managed_identity"}
    state["config"].write_text(yaml.safe_dump(config))
    monkeypatch.setenv("AZURE_TENANT_ID", "setup-tenant")
    monkeypatch.setenv("AZURE_CLIENT_ID", "setup-client")

    assert run("--item-id", _AGENT) == 0
    assert state["credentials"][0].mode == "managed_identity"


def test_inspection_summarizes_parts_without_exposing_definition(
    inspector, capsys
) -> None:
    run, state = inspector

    assert run("--item-id", _AGENT.upper()) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    content = base64.b64decode(state["definition"]["parts"][0]["payload"])
    assert result["item"] == _item()
    assert result["parts"] == [
        {
            "path": state["definition"]["parts"][0]["path"],
            "payloadType": "InlineBase64",
            "sizeBytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
    ]
    assert "definition" not in result
    assert "private" not in captured.out
    assert state["definition"]["parts"][0]["payload"] not in captured.out
    assert state["calls"] == [
        ("GET", f"/v1/workspaces/{_WORKSPACE}/items/{_AGENT}"),
        ("POST", f"/v1/workspaces/{_WORKSPACE}/dataAgents/{_AGENT}/getDefinition"),
    ]


def test_inspection_discloses_full_definition_only_with_explicit_opt_in(
    inspector, capsys
) -> None:
    run, state = inspector

    assert run("--item-id", _AGENT, "--include-definition") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["definition"] == state["definition"]


def test_inspection_can_resolve_a_unique_name_without_creating_an_item(
    inspector, capsys
) -> None:
    run, state = inspector

    assert run("--name", "ai ops data agent") == 0
    assert json.loads(capsys.readouterr().out)["item"]["id"] == _AGENT
    assert state["calls"] == [
        ("GET", f"/v1/workspaces/{_WORKSPACE}/items"),
        ("POST", f"/v1/workspaces/{_WORKSPACE}/dataAgents/{_AGENT}/getDefinition"),
    ]


def test_inspection_does_not_create_a_missing_or_inaccessible_agent(
    inspector, capsys
) -> None:
    run, state = inspector
    state["items"] = []

    assert run("--name", "AI Ops Data Agent") == 1
    assert "not found or accessible" in capsys.readouterr().err
    assert state["calls"] == [("GET", f"/v1/workspaces/{_WORKSPACE}/items")]


def test_inspection_rejects_ambiguous_names_without_reading_a_definition(
    inspector, capsys
) -> None:
    run, state = inspector
    state["items"] = [_item(), _item(id=_OTHER, displayName="ai ops data agent")]

    assert run("--name", "AI Ops Data Agent") == 1
    assert "Multiple" in capsys.readouterr().err
    assert state["calls"] == [("GET", f"/v1/workspaces/{_WORKSPACE}/items")]


@pytest.mark.parametrize(
    ("field", "value"), [("workspaceId", _OTHER), ("id", _OTHER), ("type", "Report")]
)
def test_inspection_verifies_item_metadata_before_reading_definition(
    inspector, field, value, capsys
) -> None:
    run, state = inspector
    state["item"] = _item(**{field: value})

    assert run("--item-id", _AGENT) == 1
    assert "metadata" in capsys.readouterr().err
    assert state["calls"] == [("GET", f"/v1/workspaces/{_WORKSPACE}/items/{_AGENT}")]


@pytest.mark.parametrize(
    "item_id", ["", "../other", "00000000-0000-0000-0000-000000000000"]
)
def test_inspection_rejects_invalid_item_ids_before_authentication(
    inspector, item_id, capsys
) -> None:
    run, state = inspector

    assert run("--item-id", item_id) == 1
    assert "item ID" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["calls"] == []


def test_inspection_rejects_invalid_workspace_before_authentication(
    inspector, capsys
) -> None:
    run, state = inspector
    config = yaml.safe_load(state["config"].read_text())
    config["fabric"]["workspace_id"] = "../other"
    state["config"].write_text(yaml.safe_dump(config))

    assert run("--item-id", _AGENT) == 1
    assert "workspace_id" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["calls"] == []


def test_inspection_rejects_malformed_definition_without_reporting_success(
    inspector, capsys
) -> None:
    run, state = inspector
    state["definition"] = {
        "parts": [{"path": "config", "payloadType": "InlineBase64", "payload": "bad"}]
    }

    assert run("--item-id", _AGENT) == 1
    captured = capsys.readouterr()
    assert "base64" in captured.err
    assert captured.out == ""


def test_inspection_propagates_permission_failure_without_mutation(inspector) -> None:
    run, state = inspector
    state["definition_status"] = 403

    with pytest.raises(httpx.HTTPStatusError) as error:
        run("--item-id", _AGENT)
    assert error.value.response.status_code == 403
    assert state["calls"] == [
        ("GET", f"/v1/workspaces/{_WORKSPACE}/items/{_AGENT}"),
        ("POST", f"/v1/workspaces/{_WORKSPACE}/dataAgents/{_AGENT}/getDefinition"),
    ]
