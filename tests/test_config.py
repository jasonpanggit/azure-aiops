from __future__ import annotations

from pathlib import Path

from onboarding.config import ConnectorConfig


def test_relative_output_dir_resolves_from_config_directory(tmp_path: Path) -> None:
    config_dir = tmp_path / "deployment"
    config_dir.mkdir()
    config = config_dir / "config.yaml"
    config.write_text("storage:\n  output_dir: ./datasets\n")

    loaded = ConnectorConfig.load(config)

    assert loaded.output_dir == (config_dir / "datasets").resolve()


def test_remote_output_dir_is_preserved_as_uri(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    root = "abfss://ws-aiops@onelake.dfs.fabric.microsoft.com/lakehouse/Files/discovery"
    config.write_text(f"storage:\n  output_dir: {root}\n")

    loaded = ConnectorConfig.load(config)

    assert loaded.output_dir == root


def test_connector_output_override_preserves_deployed_precedence(tmp_path: Path, monkeypatch) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("storage:\n  output_dir: ./yaml-data\n")
    root = "abfss://validation@onelake.dfs.fabric.microsoft.com/lakehouse/Files/inventory"
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AIOPS_CONNECTOR_OUTPUT_DIR", root)

    assert ConnectorConfig.load(config).output_dir == root
    monkeypatch.setenv("AIOPS_CONNECTOR_OUTPUT_DIR", "")
    assert ConnectorConfig.load(config).output_dir == (tmp_path / "yaml-data").resolve()


def test_production_defaults_use_preinstalled_mcp_and_bounded_runtime(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("storage:\n  output_dir: ./data\n")

    loaded = ConnectorConfig.load(config)

    assert loaded.azure_mcp_command == ("azmcp",)
    assert loaded.command_timeout_seconds == 60
    assert loaded.max_query_workers == 5
    assert loaded.retain_raw_queries is False
