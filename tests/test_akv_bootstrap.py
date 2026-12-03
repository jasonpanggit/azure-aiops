"""Focused tests for managed-identity Key Vault startup synchronization."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from api.akv_bootstrap import sync_fabric_config, sync_secrets


class Secret:
    def __init__(self, value: str) -> None:
        self.value = value


class Client:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = values or {}
        self.writes: list[tuple[str, str]] = []

    def get_secret(self, name: str):
        if name not in self.values:
            error = RuntimeError("missing")
            error.status_code = 404
            raise error
        return Secret(self.values[name])

    def set_secret(self, name: str, value: str):
        self.writes.append((name, value))
        self.values[name] = value


def test_disabled_bootstrap_is_a_noop():
    assert sync_secrets(env={"AIOPS_AKV_BOOTSTRAP_ENABLED": "false"}) == 0


def test_fabric_config_without_json_preserves_file(tmp_path):
    path = tmp_path / "fabric.yaml"
    path.write_text("original")
    assert not sync_fabric_config(env={"AIOPS_FABRIC_CONFIG": str(path)})
    assert path.read_text() == "original"


def test_fabric_config_installs_validated_json_atomically(tmp_path):
    original = json.loads(json.dumps(
        yaml.safe_load(Path("fabric.config.deploy.yaml").read_text())
    ))
    original["fabric"]["require_runtime_bindings"] = False
    original["fabric"]["workspace_id"] = "requested-workspace"
    original["fabric"]["lakehouse_id"] = "requested-lakehouse"
    original["fabric"]["source_data_root"] = (
        "abfss://requested-workspace@onelake.dfs.fabric.microsoft.com/"
        "requested-lakehouse/Files/aiops"
    )
    original["fabric"]["auth"]["managed_identity_client_id"] = "attached-client"
    raw = json.dumps(original)
    path = tmp_path / "fabric.yaml"
    path.write_text("original")
    assert sync_fabric_config(env={
        "AIOPS_FABRIC_CONFIG": str(path),
        "AIOPS_FABRIC_CONFIG_JSON": raw,
        "AZURE_CLIENT_ID": "attached-client",
        "FABRIC_WORKSPACE_ID": original["fabric"]["workspace_id"],
        "FABRIC_LAKEHOUSE_ID": original["fabric"]["lakehouse_id"],
    })
    assert json.loads(path.read_text()) == original
    assert not list(tmp_path.glob(".fabric-config-*"))
    assert path.stat().st_mode & 0o777 == 0o600


def test_fabric_config_accepts_case_variants_of_identity_and_item_ids(tmp_path):
    payload = {
        "fabric": {
            "workspace_id": "workspace-id",
            "lakehouse_id": "lakehouse-id",
            "auth": {
                "mode": "managed_identity",
                "managed_identity_client_id": "client-id",
            },
        }
    }
    path = tmp_path / "fabric.yaml"
    assert sync_fabric_config(
        env={
            "AIOPS_FABRIC_CONFIG": str(path),
            "AIOPS_FABRIC_CONFIG_JSON": json.dumps(payload),
            "AZURE_CLIENT_ID": "CLIENT-ID",
            "FABRIC_WORKSPACE_ID": "WORKSPACE-ID",
            "FABRIC_LAKEHOUSE_ID": "LAKEHOUSE-ID",
        }
    )
    assert json.loads(path.read_text()) == payload


@pytest.mark.parametrize("raw", [
    "{", "[]", '{"fabric":{}}',
    '{"fabric":{"auth":{"mode":"managed_identity","managed_identity_client_id":"wrong"}}}',
])
def test_fabric_config_rejects_invalid_input_without_overwrite(tmp_path, raw):
    path = tmp_path / "fabric.yaml"
    path.write_text("original")
    with pytest.raises((RuntimeError, TypeError)):
        sync_fabric_config(env={
            "AIOPS_FABRIC_CONFIG": str(path),
            "AIOPS_FABRIC_CONFIG_JSON": raw,
            "AZURE_CLIENT_ID": "attached-client",
        })
    assert path.read_text() == "original"


def test_fabric_config_validates_requested_file_not_ambient_override(
    tmp_path, monkeypatch
):
    path = tmp_path / "fabric.yaml"
    path.write_text("original")
    monkeypatch.setenv(
        "AIOPS_FABRIC_CONFIG_JSON",
        json.dumps({
            "fabric": {
                "workspace_id": "ambient-workspace",
                "lakehouse_id": "ambient-lakehouse",
            }
        }),
    )
    raw = json.dumps({
        "fabric": {
            "auth": {
                "mode": "managed_identity",
                "managed_identity_client_id": "attached-client",
            },
            "topology_pipeline": {"enabled": "invalid"},
        }
    })

    with pytest.raises(TypeError, match="topology_pipeline.enabled"):
        sync_fabric_config(env={
            "AIOPS_FABRIC_CONFIG": str(path),
            "AIOPS_FABRIC_CONFIG_JSON": raw,
            "AZURE_CLIENT_ID": "attached-client",
        })

    assert path.read_text() == "original"
    assert not list(tmp_path.glob(".fabric-config-*"))


def test_fabric_config_installs_requested_file_despite_invalid_ambient_override(
    tmp_path, monkeypatch
):
    path = tmp_path / "fabric.yaml"
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG_JSON", "not valid json")
    raw = json.dumps({
        "fabric": {
            "workspace_id": "requested-workspace",
            "lakehouse_id": "requested-lakehouse",
            "auth": {
                "mode": "managed_identity",
                "managed_identity_client_id": "attached-client",
            },
        }
    })

    assert sync_fabric_config(env={
        "AIOPS_FABRIC_CONFIG": str(path),
        "AIOPS_FABRIC_CONFIG_JSON": raw,
        "AZURE_CLIENT_ID": "attached-client",
    })
    assert json.loads(path.read_text()) == json.loads(raw)
    assert not list(tmp_path.glob(".fabric-config-*"))


def test_bootstrap_writes_missing_secrets_and_uses_explicit_mapping():
    client = Client()
    env = {
        "AIOPS_AKV_BOOTSTRAP_ENABLED": "true",
        "AIOPS_CONNECTION_KEY_VAULT": "ops-kv",
        "AIOPS_AKV_BOOTSTRAP_SECRETS": '{"api-tokens":"AIOPS_API_TOKENS"}',
        "AIOPS_API_TOKENS": "opaque-token",
        "AZURE_CLIENT_ID": "managed-identity-id",
    }

    def factory(vault: str, identity: str):
        assert vault == "ops-kv"
        assert identity == "managed-identity-id"
        return client

    assert sync_secrets(env=env, client_factory=factory) == 1
    assert client.writes == [("api-tokens", "opaque-token")]


def test_bootstrap_does_not_create_a_new_version_when_value_is_unchanged():
    client = Client({"api-tokens": "opaque-token"})
    env = {
        "AIOPS_AKV_BOOTSTRAP_ENABLED": "true",
        "AIOPS_CONNECTION_KEY_VAULT": "ops-kv",
        "AIOPS_AKV_BOOTSTRAP_SECRETS": '{"api-tokens":"AIOPS_API_TOKENS"}',
        "AIOPS_API_TOKENS": "opaque-token",
    }

    assert sync_secrets(env=env, client_factory=lambda _vault, _identity: client) == 0
    assert client.writes == []


def test_enabled_bootstrap_requires_source_values():
    env = {
        "AIOPS_AKV_BOOTSTRAP_ENABLED": "true",
        "AIOPS_CONNECTION_KEY_VAULT": "ops-kv",
        "AIOPS_AKV_BOOTSTRAP_SECRETS": '{"api-tokens":"AIOPS_API_TOKENS"}',
    }
    with pytest.raises(RuntimeError, match="source AIOPS_API_TOKENS is empty"):
        sync_secrets(env=env, client_factory=lambda _vault, _identity: Client())


def test_bootstrap_rejects_invalid_or_unsafe_mappings():
    base = {
        "AIOPS_AKV_BOOTSTRAP_ENABLED": "true",
        "AIOPS_CONNECTION_KEY_VAULT": "ops-kv",
        "AIOPS_API_TOKENS": "opaque-token",
    }
    with pytest.raises(TypeError, match="must be a JSON object"):
        sync_secrets(
            env={**base, "AIOPS_AKV_BOOTSTRAP_SECRETS": "[]"},
            client_factory=lambda _vault, _identity: Client(),
        )
    with pytest.raises(RuntimeError, match="Key Vault-safe"):
        sync_secrets(
            env={**base, "AIOPS_AKV_BOOTSTRAP_SECRETS": '{"bad/name":"AIOPS_API_TOKENS"}'},
            client_factory=lambda _vault, _identity: Client(),
        )
