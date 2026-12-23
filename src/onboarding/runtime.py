"""Wiring that binds onboarding to connector config and ingestion.

Keeps the service transport-agnostic: the CLI (and later an API) build the
same object graph through :func:`build_onboarding_service`.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from onboarding.config import ConnectorConfig
from ontology.subscription_connection import SubscriptionConnection

from .azure_clients import (
    AzureCostManagementClient,
    AzureMonitorMetricsClient,
    AzureResourceGraphClient,
)
from .credentials import (
    CredentialResolver,
    SecretNotFoundError,
    SecretWriter,
    default_secret_provider,
)
from .discovery_source import AzureResourceGraphSource, CostActualsSource
from .ingestion_service import IngestionService
from .metadata import BusinessMetadata
from .monitor_logs import AzureMonitorLogsClient, LogsQueryLimits
from .monitor_prometheus import AzureMonitorPrometheusClient
from .paths import connection_dataset_root
from .query_catalog import MonitorLineageSourceBinding
from .registry import ConnectionRegistry
from .service import SubscriptionOnboardingService
from .sync import ConnectionSyncCoordinator
from .validation import ArgConnectionProbe, ConnectionValidator


def build_onboarding_service(
    config: ConnectorConfig,
    *,
    resolver: CredentialResolver | None = None,
    secret_writer: SecretWriter | None = None,
    arg_client: Any = None,
    config_path: str = "",
    fabric_config_path: str = "",
    source_lock_root: str | Path | None = None,
) -> SubscriptionOnboardingService:
    """Build the onboarding service, wired for connection-scoped sync.

    ``config_path`` and ``fabric_config_path`` remain accepted for call-site
    compatibility, but this runtime no longer constructs an API-owned Fabric
    publisher. Manual ontology refresh is durable intake only; the scheduled
    coordinator dispatches through the separately authorized publisher.
    Connection ingestion remains available through ``sync``/``sync_async``.
    When supplied, ``source_lock_root`` coordinates those syncs with shared
    inventory publication even if the registry uses a different root.
    """
    credential_resolver = resolver or CredentialResolver(provider=default_secret_provider())
    arg_factory = (
        (lambda _connection: arg_client)
        if arg_client is not None
        else lambda connection: build_connection_arg_client(
            config, connection, credential_resolver
        )
    )

    def preflight_validator(isolated_resolver: CredentialResolver) -> ConnectionValidator:
        return ConnectionValidator(
            probe=ArgConnectionProbe(
                resolver=isolated_resolver,
                arg_client_factory=(
                    (lambda _connection: arg_client)
                    if arg_client is not None
                    else lambda connection: build_connection_arg_client(
                        config, connection, isolated_resolver
                    )
                ),
            )
        )

    def connection_ingestion(connection: SubscriptionConnection) -> IngestionService:
        binding = None
        if not urlparse(str(config.output_dir)).scheme:
            home = Path(config.output_dir).expanduser().resolve()
            root = Path(connection_dataset_root(home, connection.connection_id))
            if root.resolve() == root and connection.tenant_id and connection.subscription_id:
                binding = MonitorLineageSourceBinding(
                    root=root, connection_id=connection.connection_id,
                    tenant_id=connection.tenant_id, subscription_id=connection.subscription_id,
                )
        return build_connection_ingestion(
            config, connection, credential_resolver, monitor_lineage_binding=binding,
        )

    coordinator = ConnectionSyncCoordinator(
        config.output_dir,
        ingestion_factory=connection_ingestion,
        publish_timeout_seconds=config.publish_timeout_seconds,
    )
    service = SubscriptionOnboardingService(
        config.output_dir,
        registry=ConnectionRegistry(config.output_dir),
        validator=ConnectionValidator(
            probe=ArgConnectionProbe(
                resolver=credential_resolver,
                arg_client_factory=arg_factory,
            )
        ),
        sync_coordinator=coordinator,
        resolver=credential_resolver,
        secret_writer=secret_writer,
        preflight_validator_factory=preflight_validator,
        source_lock_root=source_lock_root,
    )
    return service


def build_connection_ingestion(
    config: ConnectorConfig,
    connection: SubscriptionConnection,
    resolver: CredentialResolver | None = None,
    *,
    retirement_safe_partitioning: bool = False,
    inventory_read_port: Any = None,
    monitor_lineage_binding: MonitorLineageSourceBinding | None = None,
) -> IngestionService:
    """Ingestion scoped to exactly one connection's subscription and dataset root."""
    scoped = dataclasses.replace(
        config,
        output_dir=connection_dataset_root(config.output_dir, connection.connection_id),
        subscriptions=(connection.subscription_id,),
        management_groups=(),
        tenant_id=connection.tenant_id,
        connection_context=connection_context(connection),
    )
    if monitor_lineage_binding is not None and (
        retirement_safe_partitioning
        or urlparse(str(scoped.output_dir)).scheme
        or Path(scoped.output_dir).expanduser().resolve() != monitor_lineage_binding.root
        or connection.connection_id != monitor_lineage_binding.connection_id
        or connection.tenant_id != monitor_lineage_binding.tenant_id
        or connection.subscription_id != monitor_lineage_binding.subscription_id
    ):
        monitor_lineage_binding = None
    source = AzureResourceGraphSource(
        mcp=None,
        arg=build_connection_arg_client(scoped, connection, resolver),
        tenant_id=connection.tenant_id,
        connection_id=connection.connection_id,
        max_workers=scoped.max_query_workers,
        management_group_ids=(),
        retirement_safe_partitioning=retirement_safe_partitioning,
        monitor_lineage_binding=monitor_lineage_binding,
    )
    # The connection-scoped factory is the sole Logs authority. It supplies
    # the credential and hard query limits; IngestionService supplies only
    # server-discovered workspaces to the fixed Container Insights methods.
    logs_client = build_connection_logs_client(scoped, connection, resolver)
    cost_source = (
        CostActualsSource(cost=build_connection_cost_client(scoped, connection, resolver))
        if scoped.cost_management_enabled
        else None
    )
    return IngestionService(
        scoped,
        source=source,
        cost_source=cost_source,
        logs_client=logs_client,
        inventory_read_port=inventory_read_port,
    )


def build_connection_inventory_pipeline(
    config: ConnectorConfig,
    connection: SubscriptionConnection,
    resolver: CredentialResolver | None = None,
) -> Any:
    """Build an ``InventoryPipeline`` scoped to exactly one connection.

    Mirrors :func:`build_connection_ingestion`: the pipeline is scoped to the
    connection's subscription and writes into that connection's isolated
    ``connections/<slug>/`` dataset root. No Fabric publisher is attached here
    -- only the merged, multi-connection snapshot should be published to
    Fabric, so each connection's raw run stays purely local/staging.
    """
    from intelligence.inventory.pipeline import InventoryPipeline

    scoped = dataclasses.replace(
        config,
        output_dir=connection_dataset_root(config.output_dir, connection.connection_id),
        subscriptions=(connection.subscription_id,),
        management_groups=(),
        tenant_id=connection.tenant_id,
        connection_context=connection_context(connection),
    )
    source = AzureResourceGraphSource(
        mcp=None,
        arg=build_connection_arg_client(scoped, connection, resolver),
        tenant_id=connection.tenant_id,
        connection_id=connection.connection_id,
        max_workers=scoped.max_query_workers,
        management_group_ids=(),
    )
    logs_client = build_connection_logs_client(scoped, connection, resolver)
    return InventoryPipeline(scoped, source=source, logs_client=logs_client)


def build_connection_arg_client(
    config: ConnectorConfig,
    connection: SubscriptionConnection,
    resolver: CredentialResolver | None = None,
) -> AzureResourceGraphClient:
    """Build an ARG client authenticated with one connection's service principal."""
    return AzureResourceGraphClient(
        build_connection_credential(connection, resolver),
        page_size=config.page_size,
        max_pages=config.max_pages,
        timeout=config.command_timeout_seconds,
    )


def build_connection_cost_client(
    config: ConnectorConfig,
    connection: SubscriptionConnection,
    resolver: CredentialResolver | None = None,
) -> AzureCostManagementClient:
    """Build a Cost Management client authenticated with one connection SPN."""
    return AzureCostManagementClient(
        build_connection_credential(connection, resolver),
        timeout=config.command_timeout_seconds,
        max_workers=config.max_query_workers,
    )


def build_connection_monitor_metrics_client(
    config: ConnectorConfig,
    connection: SubscriptionConnection,
    resolver: CredentialResolver | None = None,
) -> AzureMonitorMetricsClient:
    """Build a Monitor Metrics client authenticated with one connection SPN."""
    return AzureMonitorMetricsClient(
        build_connection_credential(connection, resolver),
        timeout=config.command_timeout_seconds,
    )


def build_connection_logs_client(
    config: ConnectorConfig,
    connection: SubscriptionConnection,
    resolver: CredentialResolver | None = None,
) -> AzureMonitorLogsClient:
    """Build a Logs Query client using the connection's selected identity.

    Mirrors :func:`build_connection_monitor_metrics_client` but targets the
    Azure Monitor Logs Query API (KQL), used for classic guest performance
    counters (memory/disk-free) that the platform Metrics API cannot supply.
    """
    return AzureMonitorLogsClient(
        build_connection_credential(connection, resolver),
        limits=LogsQueryLimits(timeout_seconds=config.command_timeout_seconds),
    )


def build_connection_prometheus_client(
    config: ConnectorConfig,
    connection: SubscriptionConnection,
    resolver: CredentialResolver | None = None,
) -> AzureMonitorPrometheusClient:
    """Build a Prometheus client using the connection's selected identity.

    Mirrors :func:`build_connection_logs_client` but targets the managed-
    Prometheus PromQL API, used for OpenTelemetry-based guest metrics
    (memory/disk-free) that land in an Azure Monitor Workspace instead of a
    Log Analytics workspace.
    """
    return AzureMonitorPrometheusClient(
        build_connection_credential(connection, resolver),
        timeout=config.command_timeout_seconds,
    )


def build_connection_credential(
    connection: SubscriptionConnection,
    resolver: CredentialResolver | None = None,
) -> Any:
    """Resolve one subscription connection's service-principal credential."""
    credential = connection.credential
    if credential is None or credential.kind != "service_principal":
        raise SecretNotFoundError(
            f"Subscription connection '{connection.connection_id}' requires a "
            "service_principal credential"
        )
    credential_resolver = resolver or CredentialResolver(
        provider=default_secret_provider()
    )
    return credential_resolver.build(credential)


def connection_cache_identity(connection: SubscriptionConnection) -> tuple[str, ...]:
    """Return the complete non-secret identity used to partition live-data caches."""
    credential = connection.credential
    return (
        str(connection.tenant_id).casefold(),
        str(connection.subscription_id).casefold(),
        str(connection.connection_id).casefold(),
        str(getattr(credential, "credential_id", "") or "").casefold(),
        str(getattr(credential, "kind", "") or "").casefold(),
        str(getattr(credential, "tenant_id", "") or "").casefold(),
        str(getattr(credential, "client_id", "") or "").casefold(),
        str(getattr(credential, "secret_ref", "") or ""),
    )


def connection_context(connection: SubscriptionConnection) -> dict[str, str]:
    """Connection identity and business metadata stamped onto every ingested row.

    This is what allows the ontology layer to emit ``SubscriptionConnection`` and
    ``ConnectionHealth`` entities from real ingestion, and what supplies the
    ``mapped_to``/``supports`` lineage edges to Environment and Business Service.
    """
    business = BusinessMetadata.from_mapping(connection.metadata.get("business") or {})
    context: dict[str, str] = {
        "connection_id": connection.connection_id,
        "connection_name": connection.name or connection.connection_id,
    }
    health = getattr(connection.health, "status", "") if connection.health else ""
    optional = {
        "connection_health_status": health,
        "environment_name": business.environment,
        "business_service_name": business.business_service,
        "application_name": business.application,
        "owner_name": business.project_owner,
        "support_team_name": business.support_team,
        "criticality": business.criticality,
        "cost_center": business.cost_center,
    }
    context.update({key: str(value) for key, value in optional.items() if value})
    return context


__all__ = [
    "build_connection_arg_client",
    "build_connection_cost_client",
    "build_connection_credential",
    "build_connection_ingestion",
    "build_connection_inventory_pipeline",
    "build_connection_logs_client",
    "build_connection_monitor_metrics_client",
    "build_connection_prometheus_client",
    "build_onboarding_service",
    "connection_cache_identity",
    "connection_context",
]
