"""Startup synchronization of explicitly configured values into Key Vault.

This module is intentionally opt-in. Container Apps supplies the values through
secret-backed environment variables, while the user-assigned managed identity
authenticates to Key Vault. Only the ``secret_name -> environment_variable``
mapping in ``AIOPS_AKV_BOOTSTRAP_SECRETS`` is copied; arbitrary environment
variables are never scanned or persisted.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)
_SECRET_NAME = re.compile(r"^[0-9A-Za-z-]{1,127}$")
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")


def _client_factory(vault_name: str, managed_identity_client_id: str):
    from azure.identity import DefaultAzureCredential
    from azure.keyvault.secrets import SecretClient

    credential = DefaultAzureCredential(
        managed_identity_client_id=managed_identity_client_id or None
    )
    return SecretClient(
        vault_url=f"https://{vault_name}.vault.azure.net",
        credential=credential,
    )


def _load_mapping(raw: str) -> dict[str, str]:
    try:
        payload = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError("AIOPS_AKV_BOOTSTRAP_SECRETS is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise TypeError("AIOPS_AKV_BOOTSTRAP_SECRETS must be a JSON object")

    mapping: dict[str, str] = {}
    for secret_name, environment_name in payload.items():
        if (
            not isinstance(secret_name, str)
            or not _SECRET_NAME.fullmatch(secret_name)
            or not isinstance(environment_name, str)
            or not _ENV_NAME.fullmatch(environment_name)
        ):
            raise RuntimeError(
                "AIOPS_AKV_BOOTSTRAP_SECRETS entries must map a Key Vault-safe "
                "secret name to an uppercase environment variable"
            )
        mapping[secret_name] = environment_name
    return mapping


def sync_secrets(
    *,
    env: Mapping[str, str] | None = None,
    client_factory: Callable[[str, str], Any] | None = None,
) -> int:
    """Copy configured secret-backed environment values into Key Vault.

    Returns the number of secrets created or updated. An enabled sync with a
    missing vault, mapping, or source value raises ``RuntimeError`` so a
    deployment cannot appear healthy while its secret bootstrap failed.
    """

    environment = env if env is not None else os.environ
    enabled = str(environment.get("AIOPS_AKV_BOOTSTRAP_ENABLED", "")).casefold()
    if enabled not in {"1", "true", "yes"}:
        return 0

    vault_name = str(environment.get("AIOPS_CONNECTION_KEY_VAULT", "")).strip()
    if not vault_name:
        raise RuntimeError(
            "AIOPS_AKV_BOOTSTRAP_ENABLED requires AIOPS_CONNECTION_KEY_VAULT"
        )
    mapping = _load_mapping(environment.get("AIOPS_AKV_BOOTSTRAP_SECRETS", "{}"))
    if not mapping:
        raise RuntimeError(
            "AIOPS_AKV_BOOTSTRAP_ENABLED requires at least one configured secret"
        )

    factory = client_factory or _client_factory
    client = factory(vault_name, str(environment.get("AZURE_CLIENT_ID", "")).strip())
    changed = 0
    for secret_name, environment_name in mapping.items():
        value = str(environment.get(environment_name, ""))
        if not value:
            raise RuntimeError(
                f"Configured Key Vault bootstrap source {environment_name} is empty"
            )
        try:
            existing = client.get_secret(secret_name)
            existing_value = str(getattr(existing, "value", existing) or "")
        except Exception as exc:
            if getattr(exc, "status_code", None) == 404 or exc.__class__.__name__ == "ResourceNotFoundError":
                existing_value = ""
            else:
                _LOGGER.warning("key_vault_bootstrap_read_failed secret=%s", secret_name)
                raise RuntimeError(
                    f"Unable to read bootstrap secret {secret_name!r} from Key Vault"
                ) from exc
        if existing_value == value:
            continue
        try:
            client.set_secret(secret_name, value)
        except Exception as exc:
            _LOGGER.warning("key_vault_bootstrap_write_failed secret=%s", secret_name)
            raise RuntimeError(
                f"Unable to write bootstrap secret {secret_name!r} to Key Vault"
            ) from exc
        changed += 1

    _LOGGER.info(
        "key_vault_bootstrap_complete vault=%s configured=%d changed=%d",
        vault_name,
        len(mapping),
        changed,
    )
    return changed


def sync_fabric_config(*, env: Mapping[str, str] | None = None) -> bool:
    """Atomically install explicit runtime Fabric JSON before API startup.

    File-only deployments remain unchanged. Explicit JSON must be valid and
    match the configured API identity and target; invalid input stops startup.
    """
    environment = env if env is not None else os.environ
    raw = environment.get("AIOPS_FABRIC_CONFIG_JSON", "").strip()
    if not raw:
        return False
    path = environment.get("AIOPS_FABRIC_CONFIG", "").strip()
    if not path:
        raise RuntimeError("Fabric JSON requires AIOPS_FABRIC_CONFIG")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("AIOPS_FABRIC_CONFIG_JSON is not valid JSON") from exc
    fabric = payload.get("fabric") if isinstance(payload, dict) else None
    if not isinstance(fabric, dict):
        raise TypeError("Fabric JSON requires a fabric object")
    auth = fabric.get("auth")
    if not isinstance(auth, dict) or auth.get("mode") != "managed_identity":
        raise RuntimeError("Runtime Fabric JSON requires managed identity")
    client_id = environment.get("AZURE_CLIENT_ID", "").strip()
    if not client_id or (
        str(auth.get("managed_identity_client_id") or "").casefold()
        != client_id.casefold()
    ):
        raise RuntimeError("Fabric identity does not match the API identity")
    expected_tenant = environment.get("AIOPS_DEPLOYMENT_TENANT_ID", "").strip()
    if expected_tenant and (
        str(auth.get("tenant_id") or "").casefold() != expected_tenant.casefold()
    ):
        raise RuntimeError("Fabric tenant does not match the deployment")
    expected_subscription = environment.get(
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID", ""
    ).strip()
    if bool(expected_tenant) != bool(expected_subscription):
        raise RuntimeError("Fabric deployment tenant and subscription must both be provided")
    capacity = fabric.get("capacity")
    if expected_subscription and (
        not isinstance(capacity, dict)
        or str(capacity.get("subscription_id") or "").casefold()
        != expected_subscription.casefold()
    ):
        raise RuntimeError("Fabric capacity subscription does not match the deployment")
    if expected_tenant:
        expected_home = environment.get("AIOPS_HOME", "").strip()
        if expected_home and (
            str(fabric.get("source_data_root") or "").rstrip("/")
            != expected_home.rstrip("/")
        ):
            raise RuntimeError("Fabric source root does not match the deployment")
        expected_ontology = environment.get("FABRIC_ONTOLOGY_NAME", "").strip()
        ontology = fabric.get("ontology")
        if expected_ontology and (
            not isinstance(ontology, dict)
            or ontology.get("ontology_name") != expected_ontology
        ):
            raise RuntimeError("Fabric ontology does not match the deployment")
    for key, env_key in (
        ("workspace_id", "FABRIC_WORKSPACE_ID"),
        ("lakehouse_id", "FABRIC_LAKEHOUSE_ID"),
    ):
        expected = environment.get(env_key, "").strip()
        if expected and str(fabric.get(key) or "").casefold() != expected.casefold():
            raise RuntimeError(f"Fabric {key} does not match the API target")
    from fabric.config import FabricRuntimeConfig

    destination = Path(path)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".fabric-config-", dir=destination.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w") as handle:
            handle.write(raw)
            handle.write("\n")
        FabricRuntimeConfig.load(temporary, env={})
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    _LOGGER.info("runtime_fabric_config_installed")
    return True


def main() -> None:
    """Run the startup synchronization as a fail-fast process entry point."""

    sync_fabric_config()
    sync_secrets()


if __name__ == "__main__":  # pragma: no cover - exercised by the container
    main()
