from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml


@pytest.fixture
def validator(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts/validate-lakehouse-tables.py"
    spec = importlib.util.spec_from_file_location("validate_lakehouse_tables", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.chdir(tmp_path)
    return module, script


def test_known_tables_include_fabric_and_inventory_registries(validator) -> None:
    from fabric.schema_registry import SCHEMAS
    from intelligence.inventory.fabric_contracts import (
        INVENTORY_FABRIC_SCHEMAS_BY_TABLE,
    )

    module, _script = validator
    assert module.known_table_names() == set(SCHEMAS) | set(INVENTORY_FABRIC_SCHEMAS_BY_TABLE)


@pytest.mark.parametrize("override", [None, "other-lakehouse"])
def test_validator_uses_selected_config_and_lakehouse_offline(
    validator, tmp_path, monkeypatch, override
) -> None:
    module, script = validator
    config = tmp_path / "deployment.yaml"
    config.write_text(
        yaml.safe_dump({"fabric": {"workspace_id": "workspace", "lakehouse_id": "lakehouse"}})
    )
    report_path = tmp_path / "report.json"
    arguments = [str(script), "--config", str(config), "--json-out", str(report_path)]
    if override:
        arguments += ["--lakehouse-id", override]
    monkeypatch.setattr(sys, "argv", arguments)
    observed = {}

    def writer(**kwargs):
        observed.update(kwargs)
        return object()

    class Manifest:
        def get(self, _table):
            return SimpleNamespace(disposition="active")

    def list_tables(_writer, lakehouse_id):
        observed["listed_lakehouse"] = lakehouse_id
        return {"known_table", "other_table"}

    monkeypatch.setattr(module, "build_credential", lambda _auth: object())
    monkeypatch.setattr(module, "OneLakeWriter", writer)
    monkeypatch.setattr(module, "list_lakehouse_tables", list_tables)
    monkeypatch.setattr(module, "known_table_names", lambda: {"known_table"})
    monkeypatch.setattr(module, "load_publication_manifest", lambda *_args: Manifest())

    assert module.main() == 0
    report = json.loads(report_path.read_text())
    assert report["workspace_id"] == "workspace"
    assert report["lakehouse_id"] == (override or "lakehouse")
    assert report["present_unknown"] == ["other_table"]
    assert observed["lakehouse_id"] == observed["listed_lakehouse"] == report["lakehouse_id"]
