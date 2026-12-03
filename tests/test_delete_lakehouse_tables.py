from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

_TENANT = "11111111-1111-4111-8111-111111111111"
_CLIENT = "22222222-2222-4222-8222-222222222222"
_WORKSPACE = "33333333-3333-4333-8333-333333333333"
_LAKEHOUSE = "44444444-4444-4444-8444-444444444444"
_OTHER = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


@pytest.fixture
def cleanup(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts/delete-lakehouse-tables.py"
    spec = importlib.util.spec_from_file_location("delete_lakehouse_tables", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.chdir(tmp_path)
    planning = tmp_path / ".planning"
    planning.mkdir()
    classification = planning / "table-deletion-classification.json"
    classification.write_text(
        json.dumps(
            {
                "target": {
                    "tenant_id": _TENANT,
                    "workspace_id": _WORKSPACE,
                    "lakehouse_id": _LAKEHOUSE,
                },
                "deletion_analysis": {
                    "safe_to_delete_ontology_derivatives": ["ontology_test"],
                    "safe_to_delete_unknown": ["legacy_test"],
                }
            }
        )
    )
    config = tmp_path / "deployment.yaml"
    payload = {
        "fabric": {
            "workspace_id": _WORKSPACE,
            "lakehouse_id": _LAKEHOUSE,
            "lakehouse_name": "example",
            "auth": {
                "mode": "service_principal",
                "tenant_id": _TENANT,
                "client_id": _CLIENT,
            },
        }
    }
    config.write_text(yaml.safe_dump(payload))
    (tmp_path / "fabric.config.yaml").write_text(yaml.safe_dump(payload))
    state = {
        "credentials": [],
        "writers": [],
        "deleted": [],
        "config": config,
        "classification": classification,
    }

    def credential(auth):
        state["credentials"].append(auth)
        return object()

    class Directory:
        def __init__(self, path):
            self.path = path

        def delete_directory(self):
            state["deleted"].append(self.path)

    class FileSystem:
        def get_directory_client(self, path):
            return Directory(path)

    class Service:
        def get_file_system_client(self, workspace_id):
            assert workspace_id == _WORKSPACE
            return FileSystem()

    class Writer:
        def __init__(self, **kwargs):
            state["writers"].append(kwargs)
            self.service = Service()

    monkeypatch.setattr(module, "build_credential", credential)
    monkeypatch.setattr(module, "OneLakeWriter", Writer)
    for name in (
        "AIOPS_FABRIC_CONFIG",
        "AIOPS_DEPLOYMENT_TENANT_ID",
        "AZURE_TENANT_ID",
        "AZURE_CLIENT_ID",
        "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AZURE_TENANT_ID", _TENANT)
    monkeypatch.setenv("AZURE_CLIENT_ID", _CLIENT)
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", _WORKSPACE)
    monkeypatch.setenv("FABRIC_LAKEHOUSE_ID", _LAKEHOUSE)

    def run(*arguments, include_classification=True):
        classification_args = (
            ["--classification-file", str(classification)] if include_classification else []
        )
        monkeypatch.setattr(sys, "argv", [str(script), *arguments, *classification_args])
        return module.main()

    return run, state


def test_cleanup_requires_explicit_deployment_config(cleanup, capsys) -> None:
    run, state = cleanup

    assert run() == 1
    assert "AIOPS_FABRIC_CONFIG" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
    assert state["deleted"] == []


def test_cleanup_requires_explicit_classification(cleanup, capsys) -> None:
    run, state = cleanup

    assert run("--fabric-config", str(state["config"]), include_classification=False) == 1
    assert "--classification-file" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
    assert state["deleted"] == []


def test_cleanup_does_not_echo_malformed_config_contents(cleanup, capsys) -> None:
    run, state = cleanup
    state["config"].write_text("fabric:\n  auth: ['private-config-value'\n")

    assert run("--fabric-config", str(state["config"])) == 1
    error = capsys.readouterr().err
    assert "unable to read Fabric config" in error
    assert "private-config-value" not in error
    assert state["credentials"] == []
    assert state["deleted"] == []


@pytest.mark.parametrize("selection", ["flag", "environment"])
def test_cleanup_uses_selected_config_with_matching_bindings(
    cleanup, monkeypatch, selection
) -> None:
    run, state = cleanup
    if selection == "environment":
        monkeypatch.setenv("AIOPS_FABRIC_CONFIG", str(state["config"]))
        result = run()
    else:
        result = run("--fabric-config", str(state["config"]))

    assert result == 0
    assert len(state["credentials"]) == 1
    assert state["deleted"] == [
        f"{_LAKEHOUSE}/Tables/legacy_test",
        f"{_LAKEHOUSE}/Tables/ontology_test",
    ]


@pytest.mark.parametrize(
    "name",
    ["AZURE_TENANT_ID", "AZURE_CLIENT_ID", "FABRIC_WORKSPACE_ID", "FABRIC_LAKEHOUSE_ID"],
)
def test_cleanup_requires_explicit_binding_before_authentication(
    cleanup, monkeypatch, capsys, name
) -> None:
    run, state = cleanup
    monkeypatch.delenv(name)

    assert run("--fabric-config", str(state["config"])) == 1
    assert name in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
    assert state["deleted"] == []


@pytest.mark.parametrize(
    "name",
    [
        "AZURE_TENANT_ID",
        "AIOPS_DEPLOYMENT_TENANT_ID",
        "AZURE_CLIENT_ID",
        "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID",
    ],
)
@pytest.mark.parametrize("value", [_OTHER, "invalid"])
def test_cleanup_rejects_conflicting_or_invalid_bindings_before_authentication(
    cleanup, monkeypatch, capsys, name, value
) -> None:
    run, state = cleanup
    monkeypatch.setenv(name, value)

    assert run("--fabric-config", str(state["config"])) == 1
    assert name in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
    assert state["deleted"] == []


def test_cleanup_accepts_terraform_deployment_tenant_without_azure_tenant(
    cleanup, monkeypatch
) -> None:
    run, state = cleanup
    monkeypatch.delenv("AZURE_TENANT_ID")
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", _TENANT)

    assert run("--fabric-config", str(state["config"])) == 0
    assert len(state["credentials"]) == 1


def test_cleanup_supports_managed_identity_with_target_bindings(
    cleanup, monkeypatch
) -> None:
    run, state = cleanup
    payload = yaml.safe_load(state["config"].read_text())
    payload["fabric"]["auth"] = {"mode": "managed_identity"}
    state["config"].write_text(yaml.safe_dump(payload))
    monkeypatch.delenv("AZURE_CLIENT_ID")

    assert run("--fabric-config", str(state["config"])) == 0
    assert state["credentials"][0].mode == "managed_identity"


def test_cleanup_rejects_conflicting_managed_identity_tenant(
    cleanup, monkeypatch, capsys
) -> None:
    run, state = cleanup
    payload = yaml.safe_load(state["config"].read_text())
    payload["fabric"]["auth"] = {"mode": "managed_identity", "tenant_id": _OTHER}
    state["config"].write_text(yaml.safe_dump(payload))
    monkeypatch.delenv("AZURE_CLIENT_ID")

    assert run("--fabric-config", str(state["config"])) == 1
    assert "fabric.auth.tenant_id" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["deleted"] == []


def test_cleanup_rejects_inconsistent_tenant_bindings_for_managed_identity(
    cleanup, monkeypatch, capsys
) -> None:
    run, state = cleanup
    payload = yaml.safe_load(state["config"].read_text())
    payload["fabric"]["auth"] = {"mode": "managed_identity"}
    state["config"].write_text(yaml.safe_dump(payload))
    monkeypatch.delenv("AZURE_CLIENT_ID")
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", _OTHER)

    assert run("--fabric-config", str(state["config"])) == 1
    assert "AIOPS_DEPLOYMENT_TENANT_ID" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["deleted"] == []


@pytest.mark.parametrize(
    ("configured_client", "expected_client"),
    [(_OTHER, _CLIENT), (_CLIENT, None), ("", _CLIENT)],
)
def test_cleanup_rejects_unbound_managed_identity_client(
    cleanup, monkeypatch, capsys, configured_client, expected_client
) -> None:
    run, state = cleanup
    payload = yaml.safe_load(state["config"].read_text())
    payload["fabric"]["auth"] = {
        "mode": "managed_identity",
        "managed_identity_client_id": configured_client,
    }
    state["config"].write_text(yaml.safe_dump(payload))
    if expected_client is None:
        monkeypatch.delenv("AZURE_CLIENT_ID")
    else:
        monkeypatch.setenv("AZURE_CLIENT_ID", expected_client)

    assert run("--fabric-config", str(state["config"])) == 1
    assert "AZURE_CLIENT_ID" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["deleted"] == []


def test_cleanup_accepts_matching_user_assigned_managed_identity(
    cleanup
) -> None:
    run, state = cleanup
    payload = yaml.safe_load(state["config"].read_text())
    payload["fabric"]["auth"] = {
        "mode": "managed_identity",
        "tenant_id": _TENANT,
        "managed_identity_client_id": _CLIENT,
    }
    state["config"].write_text(yaml.safe_dump(payload))

    assert run("--fabric-config", str(state["config"])) == 0
    assert state["credentials"][0].managed_identity_client_id == _CLIENT


@pytest.mark.parametrize(
    "target",
    [
        None,
        {},
        {"tenant_id": _OTHER, "workspace_id": _WORKSPACE, "lakehouse_id": _LAKEHOUSE},
        {"tenant_id": _TENANT, "workspace_id": _OTHER, "lakehouse_id": _LAKEHOUSE},
        {"tenant_id": _TENANT, "workspace_id": _WORKSPACE, "lakehouse_id": _OTHER},
        {"tenant_id": "invalid", "workspace_id": _WORKSPACE, "lakehouse_id": _LAKEHOUSE},
    ],
)
def test_cleanup_rejects_unbound_or_mismatched_classification(
    cleanup, capsys, target
) -> None:
    run, state = cleanup
    payload = json.loads(state["classification"].read_text())
    payload["target"] = target
    state["classification"].write_text(json.dumps(payload))

    assert run("--fabric-config", str(state["config"])) == 1
    assert "classification.target" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
    assert state["deleted"] == []


@pytest.mark.parametrize(
    "table",
    ["../other", "/absolute", "nested/table", "bad\\name", "bad%2fother", "", None],
)
def test_cleanup_rejects_table_paths_outside_the_tables_directory(
    cleanup, capsys, table
) -> None:
    run, state = cleanup
    payload = json.loads(state["classification"].read_text())
    payload["deletion_analysis"]["safe_to_delete_unknown"] = [table]
    state["classification"].write_text(json.dumps(payload))

    assert run("--fabric-config", str(state["config"])) == 1
    assert "table" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
    assert state["deleted"] == []


@pytest.mark.parametrize("selection", [None, {}, "table"])
def test_cleanup_requires_table_selections_to_be_lists(
    cleanup, capsys, selection
) -> None:
    run, state = cleanup
    payload = json.loads(state["classification"].read_text())
    payload["deletion_analysis"]["safe_to_delete_unknown"] = selection
    state["classification"].write_text(json.dumps(payload))

    assert run("--fabric-config", str(state["config"])) == 1
    assert "classification table selections" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["deleted"] == []


def test_cleanup_rejects_duplicate_table_selections(cleanup, capsys) -> None:
    run, state = cleanup
    payload = json.loads(state["classification"].read_text())
    payload["deletion_analysis"]["safe_to_delete_unknown"] = ["ontology_test"]
    state["classification"].write_text(json.dumps(payload))

    assert run("--fabric-config", str(state["config"])) == 1
    assert "duplicate" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
    assert state["deleted"] == []


@pytest.mark.parametrize("auth", [False, [], "invalid", 42])
def test_cleanup_rejects_non_mapping_auth_before_authentication(
    cleanup, capsys, auth
) -> None:
    run, state = cleanup
    payload = yaml.safe_load(state["config"].read_text())
    payload["fabric"]["auth"] = auth
    state["config"].write_text(yaml.safe_dump(payload))

    assert run("--fabric-config", str(state["config"])) == 1
    assert "fabric.auth" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
    assert state["deleted"] == []


def test_cleanup_rejects_unknown_auth_mode_before_authentication(
    cleanup, capsys
) -> None:
    run, state = cleanup
    payload = yaml.safe_load(state["config"].read_text())
    payload["fabric"]["auth"] = {"mode": "unknown"}
    state["config"].write_text(yaml.safe_dump(payload))

    assert run("--fabric-config", str(state["config"])) == 1
    assert "fabric.auth.mode" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
    assert state["deleted"] == []
