from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import httpx
import pytest
import yaml

_WORKSPACE = "11111111-1111-4111-8111-111111111111"
_LAKEHOUSE = "22222222-2222-4222-8222-222222222222"
_AGENT = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_OTHER = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


@pytest.fixture
def invocation(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts/deploy-relationship-suggestion-agent.py"
    spec = importlib.util.spec_from_file_location("deploy_relationship_suggestion_agent", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    config = tmp_path / "fabric.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "fabric": {
                    "workspace_id": _WORKSPACE,
                    "lakehouse_id": _LAKEHOUSE,
                    "lakehouse_name": "graph",
                    "relationship_suggestion_agent": {"item_id": _AGENT},
                }
            }
        )
    )
    state = {
        "action": "resolved",
        "published": [],
        "arguments": {},
        "config": config,
        "lakehouse_reads": 0,
        "credential_calls": 0,
        "lakehouse_error": None,
        "lakehouse_item": {
            "id": _LAKEHOUSE,
            "workspaceId": _WORKSPACE,
            "type": "Lakehouse",
            "displayName": "graph",
        },
    }

    class _LakehouseManager:
        def __init__(self, _client, _workspace):
            pass

        def resolve(self, **_kwargs):
            state["lakehouse_reads"] += 1
            if state["lakehouse_error"] is not None:
                raise state["lakehouse_error"]
            return state["lakehouse_item"]

    class _DataAgentManager:
        def __init__(self, _client, _workspace):
            pass

        def publish(self, item_id):
            state["published"].append(item_id)
            return {}

    def ensure(_manager, **kwargs):
        state["arguments"] = kwargs
        return {"id": _AGENT, "displayName": "agent", "action": state["action"]}

    def credential(_config):
        state["credential_calls"] += 1
        return object()

    monkeypatch.delenv("AZURE_TENANT_ID", raising=False)
    monkeypatch.delenv("AIOPS_DEPLOYMENT_TENANT_ID", raising=False)
    monkeypatch.delenv("AZURE_CLIENT_ID", raising=False)
    monkeypatch.delenv("FABRIC_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("FABRIC_LAKEHOUSE_ID", raising=False)
    monkeypatch.setattr(module, "build_credential", credential)
    monkeypatch.setattr(module, "FabricClient", lambda _credential: object())
    monkeypatch.setattr(module, "LakehouseManager", _LakehouseManager)
    monkeypatch.setattr(module, "DataAgentManager", _DataAgentManager)
    monkeypatch.setattr(module, "ensure_data_agent", ensure)

    def run(*arguments, include_config=True):
        argv = [str(script)]
        if include_config:
            argv.extend(["--fabric-config", str(config)])
        monkeypatch.setattr(sys, "argv", [*argv, *arguments])
        return module.main()

    return run, state


def test_missing_config_requires_explicit_deployment_binding(invocation, monkeypatch, capsys) -> None:
    run, state = invocation
    monkeypatch.delenv("AIOPS_FABRIC_CONFIG", raising=False)

    assert run(include_config=False) == 1
    assert state["arguments"] == {}
    assert "AIOPS_FABRIC_CONFIG" in capsys.readouterr().err


def test_environment_config_is_used_when_no_flag_is_given(invocation, monkeypatch) -> None:
    run, state = invocation
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG", str(state["config"]))

    assert run(include_config=False) == 0
    assert state["arguments"]["item_id"] == _AGENT


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AZURE_TENANT_ID", "different-tenant"),
        ("AIOPS_DEPLOYMENT_TENANT_ID", "different-tenant"),
        ("AZURE_CLIENT_ID", "different-client"),
    ],
)
def test_deployment_rejects_conflicting_setup_identity_before_authentication(
    invocation, monkeypatch, capsys, name, value
) -> None:
    run, state = invocation
    config = yaml.safe_load(state["config"].read_text())
    config["fabric"]["auth"] = {
        "mode": "service_principal",
        "tenant_id": "test-tenant",
        "client_id": "test-client",
    }
    state["config"].write_text(yaml.safe_dump(config))
    monkeypatch.setenv(name, value)

    assert run() == 1
    assert name in capsys.readouterr().err
    assert state["credential_calls"] == 0
    assert state["lakehouse_reads"] == 0
    assert state["arguments"] == {}


def test_deployment_accepts_matching_setup_identity(invocation, monkeypatch) -> None:
    run, state = invocation
    config = yaml.safe_load(state["config"].read_text())
    config["fabric"]["auth"] = {
        "mode": "service_principal",
        "tenant_id": "test-tenant",
        "client_id": "test-client",
    }
    state["config"].write_text(yaml.safe_dump(config))
    monkeypatch.setenv("AZURE_TENANT_ID", "TEST-TENANT")
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", "test-tenant")
    monkeypatch.setenv("AZURE_CLIENT_ID", "TEST-CLIENT")

    assert run() == 0
    assert state["credential_calls"] == 1


@pytest.mark.parametrize("name", ["FABRIC_WORKSPACE_ID", "FABRIC_LAKEHOUSE_ID"])
@pytest.mark.parametrize("value", [_OTHER, "invalid-target"])
def test_deployment_rejects_conflicting_target_before_authentication(
    invocation, monkeypatch, capsys, name, value
) -> None:
    run, state = invocation
    monkeypatch.setenv(name, value)

    assert run() == 1
    assert name in capsys.readouterr().err
    assert state["credential_calls"] == 0
    assert state["lakehouse_reads"] == 0
    assert state["published"] == []


def test_deployment_accepts_matching_targets(invocation, monkeypatch) -> None:
    run, state = invocation
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", _WORKSPACE)
    monkeypatch.setenv("FABRIC_LAKEHOUSE_ID", _LAKEHOUSE)

    assert run() == 0
    assert state["credential_calls"] == 1


def test_deployment_preserves_managed_identity_with_setup_environment(
    invocation, monkeypatch
) -> None:
    run, state = invocation
    monkeypatch.setenv("AZURE_TENANT_ID", "setup-tenant")
    monkeypatch.setenv("AZURE_CLIENT_ID", "setup-client")

    assert run() == 0
    assert state["credential_calls"] == 1


@pytest.mark.parametrize("auth", [False, [], "invalid", 42])
def test_deployment_rejects_non_mapping_auth_before_authentication(
    invocation, auth, capsys
) -> None:
    run, state = invocation
    config = yaml.safe_load(state["config"].read_text())
    config["fabric"]["auth"] = auth
    state["config"].write_text(yaml.safe_dump(config))

    assert run() == 1
    assert "fabric.auth" in capsys.readouterr().err
    assert state["credential_calls"] == 0
    assert state["lakehouse_reads"] == 0


@pytest.mark.parametrize("item_id", [None, 0, False, [], {}])
def test_malformed_configured_agent_id_does_not_trigger_creation(
    invocation, item_id, capsys
) -> None:
    run, state = invocation
    config = state["config"]
    data = yaml.safe_load(config.read_text())
    data["fabric"]["relationship_suggestion_agent"]["item_id"] = item_id
    config.write_text(yaml.safe_dump(data))

    assert run() == 1
    assert state["arguments"] == {}
    assert "item_id" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("workspace_id", "../other"),
        ("lakehouse_id", "../other"),
        ("lakehouse_id", "00000000-0000-0000-0000-000000000000"),
    ],
)
def test_invalid_deployment_ids_are_rejected_before_network(invocation, name, value) -> None:
    run, state = invocation
    config = state["config"]
    data = yaml.safe_load(config.read_text())
    data["fabric"][name] = value
    config.write_text(yaml.safe_dump(data))

    assert run() == 1
    assert state["lakehouse_reads"] == 0
    assert state["arguments"] == {}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("id", _OTHER),
        ("workspaceId", _OTHER),
        ("type", "Report"),
        ("displayName", None),
    ],
)
def test_lakehouse_metadata_must_match_deployment_before_agent_mutation(
    invocation, name, value
) -> None:
    run, state = invocation
    state["lakehouse_item"][name] = value

    assert run("--publish", "--replace-existing-definition") == 1
    assert state["arguments"] == {}
    assert state["published"] == []


def test_inactive_capacity_is_reported_without_claiming_the_lakehouse_is_missing(
    invocation, capsys
) -> None:
    run, state = invocation
    request = httpx.Request("GET", "https://api.fabric.microsoft.com/v1/lakehouses/example")
    response = httpx.Response(404, request=request, json={"errorCode": "CapacityNotActive"})
    state["lakehouse_error"] = httpx.HTTPStatusError("not found", request=request, response=response)

    assert run("--publish") == 1
    assert "CapacityNotActive" in capsys.readouterr().err
    assert state["arguments"] == {}
    assert state["published"] == []


def test_unrelated_lakehouse_errors_are_not_suppressed(invocation) -> None:
    run, state = invocation
    request = httpx.Request("GET", "https://api.fabric.microsoft.com/v1/lakehouses/example")
    response = httpx.Response(404, request=request, json={"errorCode": "ItemNotFound"})
    state["lakehouse_error"] = httpx.HTTPStatusError("not found", request=request, response=response)

    with pytest.raises(httpx.HTTPStatusError):
        run("--publish")
    assert state["arguments"] == {}


def test_existing_agent_draft_is_not_published_without_replacement_opt_in(
    invocation, capsys
) -> None:
    run, state = invocation

    assert run("--publish") == 1
    assert state["published"] == []
    assert state["arguments"]["replace_existing_definition"] is False
    assert "review" in capsys.readouterr().err.lower()


def test_existing_agent_can_be_replaced_and_published_with_explicit_opt_in(
    invocation,
) -> None:
    run, state = invocation
    state["action"] = "updated"

    assert run("--publish", "--replace-existing-definition") == 0
    assert state["arguments"]["replace_existing_definition"] is True
    assert state["published"] == [_AGENT]


def test_new_agent_can_be_published_without_replacement_opt_in(invocation) -> None:
    run, state = invocation
    state["action"] = "created"

    assert run("--publish") == 0
    assert state["arguments"]["replace_existing_definition"] is False
    assert state["published"] == [_AGENT]
