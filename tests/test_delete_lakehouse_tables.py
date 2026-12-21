from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml


@pytest.fixture
def cleanup(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts/delete-lakehouse-tables.py"
    spec = importlib.util.spec_from_file_location("delete_lakehouse_tables", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.chdir(tmp_path)

    def forbidden(*_args, **_kwargs):
        pytest.fail("cleanup must not authenticate or create a writer")

    monkeypatch.setattr(module, "build_credential", forbidden)
    monkeypatch.setattr(module, "OneLakeWriter", forbidden)
    return module, tmp_path


def test_cleanup_stops_before_authentication_without_target(cleanup, capsys) -> None:
    module, root = cleanup
    (root / "fabric.config.yaml").write_text(yaml.safe_dump({"fabric": {}}))

    assert module.main() == 1
    assert "workspace_id and lakehouse_id required" in capsys.readouterr().out


def test_cleanup_stops_before_authentication_without_classification(cleanup, capsys) -> None:
    module, root = cleanup
    (root / "fabric.config.yaml").write_text(
        yaml.safe_dump({"fabric": {"workspace_id": "workspace", "lakehouse_id": "lakehouse"}})
    )

    assert module.main() == 1
    assert "table-deletion-classification.json not found" in capsys.readouterr().out
