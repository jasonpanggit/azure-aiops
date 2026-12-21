from __future__ import annotations

from pathlib import Path

import pytest

from fabric.auth import FabricAuthConfig
from fabric.config import FabricRuntimeConfig
from fabric.deployment_bindings import FabricDeploymentBindingError
from intelligence.inventory import combine

TENANT = "11111111-1111-4111-8111-111111111111"
IDENTITY = "22222222-2222-4222-8222-222222222222"
WORKSPACE = "33333333-3333-4333-8333-333333333333"
LAKEHOUSE = "44444444-4444-4444-8444-444444444444"
OTHER = "55555555-5555-4555-8555-555555555555"


def _publication_config(monkeypatch, *, local: bool = False) -> None:
    config = FabricRuntimeConfig(
        workspace_id=WORKSPACE,
        lakehouse_id=LAKEHOUSE,
        auth=FabricAuthConfig(
            mode="managed_identity",
            tenant_id=TENANT,
            managed_identity_client_id=IDENTITY,
        ),
        source_data_root=Path("source-fixture"),
        local_onelake_root=Path("local-fixture") if local else None,
    )
    monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _path: config)
    for name in ("AZURE_TENANT_ID", "AIOPS_DEPLOYMENT_TENANT_ID"):
        monkeypatch.setenv(name, TENANT)
    monkeypatch.setenv("AZURE_CLIENT_ID", IDENTITY)
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", WORKSPACE)
    monkeypatch.setenv("FABRIC_LAKEHOUSE_ID", LAKEHOUSE)
    for name in ("AZURE_SUBSCRIPTION_ID", "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "fabric.auth.build_credential",
        lambda *_args, **_kwargs: pytest.fail("credential must not be constructed"),
    )


@pytest.mark.parametrize(
    "binding",
    [
        "AIOPS_DEPLOYMENT_TENANT_ID",
        "AZURE_CLIENT_ID",
        "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID",
    ],
)
def test_publication_rejects_stale_binding_before_source_access(
    monkeypatch, binding: str
) -> None:
    _publication_config(monkeypatch)
    monkeypatch.setenv(binding, OTHER)
    monkeypatch.setattr(
        combine,
        "DatasetStore",
        lambda *_args, **_kwargs: pytest.fail("source must not be accessed"),
    )

    with pytest.raises(FabricDeploymentBindingError, match=binding):
        combine.publish_combined_inventory_product("unused-root", "unused-config")


@pytest.mark.parametrize("local", [False, True])
def test_publication_reaches_source_for_matching_or_local_binding(monkeypatch, local: bool) -> None:
    _publication_config(monkeypatch, local=local)
    if local:
        monkeypatch.setenv("FABRIC_WORKSPACE_ID", OTHER)

    class SourceReached(Exception):
        pass

    def source_reached(*_args, **_kwargs):
        raise SourceReached

    monkeypatch.setattr(combine, "DatasetStore", source_reached)

    with pytest.raises(SourceReached):
        combine.publish_combined_inventory_product("unused-root", "unused-config")
