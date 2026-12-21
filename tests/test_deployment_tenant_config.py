"""Offline tests for deployment-scoped connector configuration."""

from __future__ import annotations

import pytest

from onboarding import runtime
from onboarding.config import ConnectorConfig
from ontology.subscription_connection import SubscriptionConnection

TENANT = "11111111-1111-4111-8111-111111111111"
SUBSCRIPTION = "22222222-2222-4222-8222-222222222222"
OTHER_TENANT = "33333333-3333-4333-8333-333333333333"
OTHER_SUBSCRIPTION = "44444444-4444-4444-8444-444444444444"


@pytest.fixture
def scoped_config(tmp_path):
    path = tmp_path / "connector.yaml"
    path.write_text("azure:\n  use_deployment_scope: true\n")
    return path


@pytest.mark.parametrize(
    ("tenant", "subscription"),
    [(TENANT, SUBSCRIPTION), (OTHER_TENANT, OTHER_SUBSCRIPTION)],
)
def test_connector_uses_selected_deployment_scope(scoped_config, tenant, subscription):
    config = ConnectorConfig.load(
        scoped_config,
        env={
            "AIOPS_DEPLOYMENT_TENANT_ID": tenant.upper(),
            "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": subscription.upper(),
        },
    )

    assert config.tenant_id == tenant
    assert config.subscriptions == (subscription,)


@pytest.mark.parametrize(
    "environment",
    [
        {},
        {"AIOPS_DEPLOYMENT_TENANT_ID": TENANT},
        {"AIOPS_DEPLOYMENT_TENANT_ID": TENANT, "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": "invalid"},
        {
            "AIOPS_DEPLOYMENT_TENANT_ID": "00000000-0000-0000-0000-000000000000",
            "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": SUBSCRIPTION,
        },
    ],
)
def test_connector_rejects_missing_or_invalid_deployment_scope(scoped_config, environment):
    with pytest.raises(ValueError, match="AIOPS_DEPLOYMENT_"):
        ConnectorConfig.load(scoped_config, env=environment)


@pytest.mark.parametrize(
    "configured_scope",
    ["tenant_id: stale-tenant", "subscriptions: [stale-subscription]", "management_groups: [old]"],
)
def test_connector_rejects_mixed_deployment_and_configured_scope(
    tmp_path, configured_scope
):
    path = tmp_path / "connector.yaml"
    path.write_text(f"azure:\n  use_deployment_scope: true\n  {configured_scope}\n")

    with pytest.raises(ValueError, match="cannot be combined"):
        ConnectorConfig.load(
            path,
            env={
                "AIOPS_DEPLOYMENT_TENANT_ID": TENANT,
                "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": SUBSCRIPTION,
            },
        )


def test_registered_connection_preserves_its_scope(scoped_config, monkeypatch):
    config = ConnectorConfig.load(
        scoped_config,
        env={
            "AIOPS_DEPLOYMENT_TENANT_ID": TENANT,
            "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": SUBSCRIPTION,
        },
    )
    monkeypatch.setattr(runtime, "build_connection_arg_client", lambda *_args: object())
    monkeypatch.setattr(runtime, "build_connection_logs_client", lambda *_args: None)
    monkeypatch.setattr(runtime, "build_connection_cost_client", lambda *_args: object())
    connection = SubscriptionConnection(
        connection_id="other",
        name="Other connection",
        tenant_id=OTHER_TENANT,
        subscription_id=OTHER_SUBSCRIPTION,
    )
    read_port = object()

    ingestion = runtime.build_connection_ingestion(config, connection, inventory_read_port=read_port)

    assert ingestion.config.tenant_id == OTHER_TENANT
    assert ingestion.config.subscriptions == (OTHER_SUBSCRIPTION,)
    assert ingestion.config.management_groups == ()
    assert ingestion.inventory_read_port is read_port
