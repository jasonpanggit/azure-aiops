from __future__ import annotations

import builtins
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

_TENANT = "11111111-1111-4111-8111-111111111111"
_CLIENT = "22222222-2222-4222-8222-222222222222"
_WORKSPACE = "33333333-3333-4333-8333-333333333333"
_LAKEHOUSE = "44444444-4444-4444-8444-444444444444"
_OTHER = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


@pytest.fixture
def validator(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts/validate-lakehouse-tables.py"
    spec = importlib.util.spec_from_file_location("validate_lakehouse_tables", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.chdir(tmp_path)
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
    config = tmp_path / "deployment.yaml"
    config.write_text(yaml.safe_dump(payload))
    (tmp_path / "fabric.config.yaml").write_text(yaml.safe_dump(payload))
    state = {
        "credentials": [],
        "writers": [],
        "lakehouses": [],
        "config": config,
        "module": module,
        "real_known_table_names": module.known_table_names,
    }

    def credential(auth):
        state["credentials"].append(auth)
        return object()

    class Writer:
        def __init__(self, **kwargs):
            state["writers"].append(kwargs)

    class Manifest:
        def get(self, _table):
            return SimpleNamespace(disposition="active")

    def list_tables(_writer, lakehouse_id):
        state["lakehouses"].append(lakehouse_id)
        return {"known_table", "other_table"}

    monkeypatch.setattr(module, "build_credential", credential)
    monkeypatch.setattr(module, "OneLakeWriter", Writer)
    monkeypatch.setattr(module, "list_lakehouse_tables", list_tables)
    monkeypatch.setattr(module, "known_table_names", lambda: {"known_table"})
    monkeypatch.setattr(module, "load_publication_manifest", lambda *_args: Manifest())
    for name in (
        "AIOPS_FABRIC_CONFIG",
        "AIOPS_DEPLOYMENT_TENANT_ID",
        "AZURE_TENANT_ID",
        "AZURE_CLIENT_ID",
        "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID",
    ):
        monkeypatch.delenv(name, raising=False)

    def run(*arguments):
        monkeypatch.setattr(sys, "argv", [str(script), *arguments])
        return module.main()

    return run, state


def test_validator_requires_explicit_deployment_config(validator, capsys) -> None:
    run, state = validator

    assert run() == 1
    assert "AIOPS_FABRIC_CONFIG" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
    assert state["lakehouses"] == []


def test_validator_does_not_echo_malformed_config_contents(validator, capsys) -> None:
    run, state = validator
    state["config"].write_text("fabric:\n  auth: ['private-config-value'\n")

    assert run("--config", str(state["config"])) == 1
    error = capsys.readouterr().err
    assert "unable to read Fabric config" in error
    assert "private-config-value" not in error
    assert state["credentials"] == []
    assert state["writers"] == []


@pytest.mark.parametrize("selection", ["flag", "environment"])
def test_validator_uses_selected_deployment_config(
    validator, monkeypatch, tmp_path, selection
) -> None:
    run, state = validator
    report_path = tmp_path / "report.json"
    if selection == "environment":
        monkeypatch.setenv("AIOPS_FABRIC_CONFIG", str(state["config"]))
        result = run("--json-out", str(report_path))
    else:
        result = run("--config", str(state["config"]), "--json-out", str(report_path))

    assert result == 0
    report = json.loads(report_path.read_text())
    assert report["workspace_id"] == _WORKSPACE
    assert report["lakehouse_id"] == _LAKEHOUSE
    assert report["present_unknown"] == ["other_table"]
    assert state["lakehouses"] == [_LAKEHOUSE]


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
def test_validator_rejects_conflicting_bindings_before_authentication(
    validator, monkeypatch, capsys, name
) -> None:
    run, state = validator
    monkeypatch.setenv(name, _OTHER)

    assert run("--config", str(state["config"])) == 1
    assert name in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
    assert state["lakehouses"] == []


def test_validator_rejects_override_outside_selected_lakehouse(
    validator, monkeypatch, capsys
) -> None:
    run, state = validator
    monkeypatch.setenv("FABRIC_LAKEHOUSE_ID", _LAKEHOUSE)

    assert run("--config", str(state["config"]), "--lakehouse-id", _OTHER) == 1
    assert "FABRIC_LAKEHOUSE_ID" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["lakehouses"] == []


def test_validator_accepts_explicit_lakehouse_override_without_binding(validator) -> None:
    run, state = validator

    assert run("--config", str(state["config"]), "--lakehouse-id", _OTHER) == 0
    assert state["lakehouses"] == [_OTHER]
    assert state["writers"][0]["lakehouse_id"] == _OTHER


def test_missing_inventory_registry_is_not_classified_as_unknown(
    validator, monkeypatch
) -> None:
    _run, state = validator
    actual_import = builtins.__import__

    def broken_import(name, *args, **kwargs):
        if name == "intelligence.inventory.fabric_contracts":
            raise ModuleNotFoundError("inventory contract unavailable")
        return actual_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", broken_import)
    with pytest.raises(ModuleNotFoundError, match="inventory contract unavailable"):
        state["real_known_table_names"]()


def test_known_tables_include_fabric_and_inventory_registries(validator) -> None:
    from fabric.schema_registry import SCHEMAS
    from intelligence.inventory.fabric_contracts import (
        INVENTORY_FABRIC_SCHEMAS_BY_TABLE,
    )

    _run, state = validator
    assert state["real_known_table_names"]() == (
        set(SCHEMAS) | set(INVENTORY_FABRIC_SCHEMAS_BY_TABLE)
    )


def test_validator_fails_before_authentication_if_inventory_registry_is_unavailable(
    validator, monkeypatch, capsys
) -> None:
    run, state = validator

    def missing_registry():
        raise ImportError("inventory contracts unavailable")

    monkeypatch.setattr(state["module"], "known_table_names", missing_registry)

    assert run("--config", str(state["config"])) == 1
    assert "required Fabric and inventory schemas" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
    assert state["lakehouses"] == []


@pytest.mark.parametrize("auth", [False, [], "invalid", 42])
def test_validator_rejects_non_mapping_auth_before_authentication(
    validator, capsys, auth
) -> None:
    run, state = validator
    payload = yaml.safe_load(state["config"].read_text())
    payload["fabric"]["auth"] = auth
    state["config"].write_text(yaml.safe_dump(payload))

    assert run("--config", str(state["config"])) == 1
    assert "fabric.auth" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["writers"] == []
