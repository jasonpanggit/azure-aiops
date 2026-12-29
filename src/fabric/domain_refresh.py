"""Independent broad-domain refresh, separate from inventory publication.

Run with ``python -m fabric.domain_refresh`` using the same configuration
environment as the inventory job. The active, qualified inventory product is
the input; this owner never acquires or publishes the inventory product.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import httpx

from fabric.config import FabricRuntimeConfig
from fabric.deployment_bindings import validate_setup_fabric_runtime
from fabric.domain_bootstrap import bootstrap_domain_connection
from fabric.graph_refresh import GraphRefresher
from fabric.product_publisher import FabricProductPublisher
from fabric.runtime import FabricRuntimeMode, build_runtime
from intelligence.inventory.fabric_publication import inventory_product_table_contracts
from intelligence.inventory.models import _subscription_from_id
from intelligence.inventory.product_reader import build_inventory_sql_adapter
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.source_provenance import (
    validate_inventory_source_provenance,
)
from onboarding.activation import publish_combined_snapshot
from onboarding.config import ConnectorConfig
from onboarding.credentials import CredentialResolver, default_secret_provider
from onboarding.log_redaction import install_log_redaction, log_ref
from onboarding.registry import ConnectionRegistry
from onboarding.runtime import build_connection_ingestion
from onboarding.service import SubscriptionOnboardingService
from onboarding.sync import ConnectionSyncCoordinator
from storage.datasets import (
    COMBINED_ACTIVATION_QUERY_VERSION,
    DatasetStore,
    source_run_binding,
)
from storage.fs import join_root
from storage.locking import RunLock
from storage.onelake_documents import OneLakeDocumentStore
from storage.renewing_run import renewing_run_lock

_INVENTORY_DATASETS = (
    "inventory/os_observations",
    "inventory/source_status",
    "inventory/software_observations",
    "inventory/software_source_status",
    "inventory/resource_observations",
)


def _report_fabric_progress(progress: Mapping[str, object]) -> None:
    print(
        json.dumps(
            {"stage": progress["stage"], "status": progress["status"]},
            sort_keys=True,
        ),
        file=sys.stderr,
        flush=True,
    )


def _exposure_state_root() -> str:
    return os.environ.get("AIOPS_HOME", "").strip() or str(Path.home() / ".aiops")


def _connection_scope(connections: list[Any]) -> dict[str, str]:
    scope = {}
    for connection in connections:
        definition = connection.to_dict()
        definition.pop("sync_state", None)
        definition.pop("health", None)
        scope[connection.connection_id] = json.dumps(
            definition, sort_keys=True, separators=(",", ":")
        )
    return scope


def _graph_refresher(state_root: str, guard: Callable[[], None]) -> GraphRefresher | None:
    workspace = os.environ.get("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", "").strip()
    graph = os.environ.get("AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID", "").strip()
    if not workspace and not graph:
        return None
    if not workspace or not graph:
        raise ValueError("Graph refresh requires both workspace and graph model ids")
    from azure.identity import DefaultAzureCredential

    return GraphRefresher(
        DefaultAzureCredential(),
        workspace_id=workspace,
        graph_model_id=graph,
        state_store=OneLakeDocumentStore(state_root),
        guard=guard,
        http_client=httpx.Client(),
    )


def _inventory_pointer_reader(
    store: DatasetStore, config: FabricRuntimeConfig
) -> FabricProductPublisher:
    options: dict[str, Any] = {}
    if store.is_remote:
        if config.local_onelake_root is not None:
            raise RuntimeError("Remote inventory state requires remote Fabric tables")
        from fabric.auth import build_credential, build_delta_storage_options
        from storage.onelake_writer import OneLakeWriter

        credential = build_credential(config.auth)
        onelake = OneLakeWriter(
            config.workspace_id,
            config.lakehouse_id,
            table_schema=config.table_schema,
            credential=credential,
        )
        options = {
            "table_root": onelake.table_uri("inventory", "inventory_product_root").rsplit("/", 1)[0],
            "storage_options_provider": lambda: build_delta_storage_options(credential),
        }
    return FabricProductPublisher(
        store,
        product_name="inventory",
        table_contracts=inventory_product_table_contracts(),
        **options,
    )


def _pinned_inventory(
    store: DatasetStore,
    source_run: str,
    connections: list[Any],
) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    manifest, datasets = store.read_verified_generation(
        source_run, required_datasets=_INVENTORY_DATASETS
    )
    if manifest.get("queryVersion") != COMBINED_ACTIVATION_QUERY_VERSION:
        raise RuntimeError("Inventory generation does not match the active connection scope")
    identities = {
        connection.connection_id: {
            "tenantId": connection.tenant_id,
            "subscriptionId": connection.subscription_id,
        }
        for connection in connections
    }
    validate_inventory_source_provenance(manifest, identities)
    tenants_by_subscription: dict[str, set[str]] = {}
    for identity in identities.values():
        tenants_by_subscription.setdefault(
            identity["subscriptionId"].casefold(), set()
        ).add(identity["tenantId"].casefold())
    subscriptions_by_connection = {
        connection_id.casefold(): identity["subscriptionId"].casefold()
        for connection_id, identity in identities.items()
    }
    for name in ("inventory/source_status", "inventory/software_source_status"):
        for row in datasets[name]:
            scope = row.get("requested_scope")
            if isinstance(scope, str):
                try:
                    scope = json.loads(scope)
                except ValueError:
                    continue
            if not isinstance(scope, Mapping):
                continue
            scoped_values = {}
            for field in ("subscription", "subscription_connection"):
                values = scope.get(field)
                if values is None:
                    continue
                if not isinstance(values, list) or any(
                    not isinstance(value, str) or not value.strip() for value in values
                ):
                    raise ValueError("Inventory source status scope is invalid")
                scoped_values[field] = {value.strip().casefold() for value in values}
            subscriptions = scoped_values.get("subscription", set())
            bound = scoped_values.get("subscription_connection", set())
            if (
                not subscriptions.issubset(tenants_by_subscription)
                or not bound.issubset(subscriptions_by_connection)
                or (bound and subscriptions and subscriptions != {
                    subscriptions_by_connection[connection_id] for connection_id in bound
                })
            ):
                raise ValueError("Inventory source status scope does not match active scope")
    for name in (
        "inventory/os_observations",
        "inventory/software_observations",
        "inventory/resource_observations",
    ):
        for row in datasets[name]:
            declared = str(row.get("subscription_id") or "").strip().casefold()
            embedded = _subscription_from_id(row.get("resource_id")).strip().casefold()
            if declared in {"unknown", "not-applicable"}:
                declared = ""
            if (
                (declared and declared not in tenants_by_subscription)
                or (embedded and embedded not in tenants_by_subscription)
                or (declared and embedded and declared != embedded)
            ):
                raise ValueError("Inventory observation is outside the active subscription scope")
            tenant = str(row.get("tenant_id") or "").strip().casefold()
            subscription = declared or embedded
            if tenant and tenant not in {"unknown", "not-applicable"} and (
                (subscription and tenant not in tenants_by_subscription[subscription])
                or (not subscription and tenant not in {
                    item for tenants in tenants_by_subscription.values() for item in tenants
                })
            ):
                raise ValueError("Inventory observation is outside the active tenant scope")
    return manifest, datasets


def run_domain_refresh_locked(
    config: ConnectorConfig,
    *,
    fabric_config_path: str,
    registry_root: str,
    assert_lock_held: Callable[[], None],
    graph_refresher: Any = None,
    combined_bootstrap_generation: str = "",
) -> dict[str, Any]:
    """Refresh all active domain sources under the caller-owned source lease."""
    assert_lock_held()
    registry = ConnectionRegistry(registry_root, require_unique_ids=True)
    connections = registry.list(include_disabled=False)
    if not connections:
        raise RuntimeError("No active subscription connections are registered")
    if combined_bootstrap_generation and len(connections) != 1:
        raise ValueError("combined history bootstrap requires exactly one active connection")
    if combined_bootstrap_generation and config.identity_source != "inventory":
        raise ValueError("combined history bootstrap requires inventory identity")
    scope = _connection_scope(connections)

    def guard() -> None:
        assert_lock_held()
        if _connection_scope(registry.list(include_disabled=False)) != scope:
            raise RuntimeError("Active connection definitions changed during domain refresh")
        assert_lock_held()

    fabric_config = FabricRuntimeConfig.load(fabric_config_path)
    if fabric_config.local_onelake_root is None:
        validate_setup_fabric_runtime(fabric_config)
    if graph_refresher is not None:
        graph_refresher.assert_ready()
    guard()
    inventory_store = DatasetStore(config.output_dir)
    pointer_reader = _inventory_pointer_reader(inventory_store, fabric_config)
    pointer = pointer_reader.read_pointer()
    if pointer.pointer is None:
        raise RuntimeError("No qualified inventory product is active")
    inventory_run = pointer.pointer.source_generation
    inventory_manifest, inventory = _pinned_inventory(
        inventory_store, inventory_run, connections
    )
    guard()

    domain_root = join_root(config.output_dir, "broad-domain-refresh")
    runtime = None
    inventory_read_port = None
    if config.identity_source == "inventory":
        generation = getattr(pointer.pointer, "active_generation", None)
        if not isinstance(generation, str) or not generation.strip():
            raise RuntimeError("Inventory product generation is missing")
        reader_runtime = build_runtime(
            dataclasses.replace(fabric_config, source_data_root=domain_root),
            mode=FabricRuntimeMode.READ,
        )
        adapter = build_inventory_sql_adapter(
            pointer_reader,
            reader_runtime.service.sql_reader,
            expected_generation=generation,
        )
        if adapter is None or adapter.source_generation() != inventory_run:
            raise RuntimeError("Inventory SQL reader does not match the pinned source")
        if pointer_reader.read_pointer() != pointer:
            raise RuntimeError("Inventory product changed during domain refresh")
        inventory_read_port = InventoryReadPort(adapter)
    resolver = CredentialResolver(provider=default_secret_provider())
    domain_config = dataclasses.replace(config, output_dir=domain_root)
    coordinator = ConnectionSyncCoordinator(
        domain_root,
        ingestion_factory=lambda connection: build_connection_ingestion(
            domain_config, connection, resolver, retirement_safe_partitioning=True,
            inventory_read_port=inventory_read_port,
        ),
    )
    service = SubscriptionOnboardingService(
        config.output_dir,
        registry=registry,
        resolver=resolver,
        reconcile_orphaned_syncs=False,
        source_lock_root=config.output_dir,
        sync_coordinator=coordinator,
    )

    runs: dict[str, str] = {}
    hashes: dict[str, str] = {}
    for connection in connections:
        guard()
        bootstrap_domain_connection(
            str(config.output_dir), domain_root, connection, assert_lock_held=guard,
            combined_source_generation=combined_bootstrap_generation,
            identity_source=config.identity_source,
        )
        result, _ = coordinator.run(
            connection,
            mode="scheduled",
            assert_source_lock_held=guard,
        )
        guard()
        if result.status != "succeeded":
            if result.message in {
                "combined_bootstrap_change_scan_unproved",
                "combined_bootstrap_overlap_unproved",
            }:
                raise RuntimeError(result.message)
            raise RuntimeError(f"Discovery failed for connection '{connection.connection_id}'")
        run, digest = source_run_binding(result.manifest)
        manifest, data = DatasetStore(
            coordinator.connection_output_dir(connection)
        ).read_verified_generation(
            run, required_datasets=("situations/source_status",)
        )
        if manifest.get("integrityHash") != digest:
            raise RuntimeError("Discovery generation does not match acquisition")
        subscriptions = manifest.get("subscriptions")
        if (
            not isinstance(subscriptions, list)
            or len(subscriptions) != 1
            or not isinstance(subscriptions[0], str)
            or subscriptions[0].casefold() != str(connection.subscription_id).casefold()
        ):
            raise RuntimeError("Discovery source subscription does not match the active connection")
        statuses = data["situations/source_status"]
        if not statuses or any(row.get("completeness") == "unavailable" for row in statuses):
            raise RuntimeError(f"Discovery source unavailable for connection '{connection.connection_id}'")
        runs[connection.connection_id] = run
        hashes[connection.connection_id] = digest

    def check_inventory_pointer() -> None:
        guard()
        if pointer_reader.read_pointer() != pointer:
            raise RuntimeError("Inventory product changed during domain refresh")
        guard()

    check_inventory_pointer()
    combined = publish_combined_snapshot(
        service,
        sorted(runs),
        domain_root,
        pinned_datasets=inventory,
        pinned_inventory_manifest=inventory_manifest,
        source_run_ids=runs,
        source_manifest_hashes=hashes,
        assert_lock_held=guard,
    )
    check_inventory_pointer()
    if runtime is None:
        runtime = build_runtime(
            dataclasses.replace(fabric_config, source_data_root=domain_root),
            mode=FabricRuntimeMode.PUBLISH,
        )
    check_inventory_pointer()
    publication = runtime.service.sync(
        replay_source_run_id=str(combined["runId"]),
        requested_scope={
            "subscription": sorted({str(connection.subscription_id) for connection in connections})
        },
        exposure_pointer_store=OneLakeDocumentStore(_exposure_state_root()),
        assert_source_lock_held=guard,
        stage_progress_callback=_report_fabric_progress,
    )
    check_inventory_pointer()
    if publication.status != "completed":
        raise RuntimeError(f"Fabric publication returned {publication.status!r}")
    if publication.source_run_id != combined["runId"]:
        raise RuntimeError("Fabric publication did not use the combined discovery generation")
    graph = None
    if graph_refresher is not None:
        check_inventory_pointer()
        graph = graph_refresher.refresh(source_run_id=publication.source_run_id)
        guard()
        if graph.get("status") != "Completed":
            raise RuntimeError("Graph refresh did not complete")
    return {
        "status": "completed",
        "connections": sorted(runs),
        "inventory_source_run": inventory_run,
        "source_generation": publication.source_run_id,
        "fabric_tables": list(publication.tables),
        "graph_refresh": graph,
    }


def hashed_connections(result: dict[str, Any] | None) -> dict[str, Any] | None:
    """Hash connection IDs for job output; run and generation IDs stay, operators feed them back in."""
    if not result or "connections" not in result:
        return result
    return {**result, "connections": [log_ref(key) for key in result["connections"]]}


def main() -> int:
    """Run a finite domain refresh using the job identity and shared lease."""
    install_log_redaction()
    names = ("AIOPS_CONFIG_PATH", "AIOPS_FABRIC_CONFIG", "AIOPS_CONNECTION_HOME")
    values = {name: os.environ.get(name, "").strip() for name in names}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ValueError("Missing domain refresh configuration: " + ", ".join(missing))
    config = ConnectorConfig.load(values["AIOPS_CONFIG_PATH"])
    with renewing_run_lock(RunLock(config.output_dir)) as lock:
        refresher = _graph_refresher(values["AIOPS_CONNECTION_HOME"], lock.assert_held)
        result = run_domain_refresh_locked(
            config,
            fabric_config_path=values["AIOPS_FABRIC_CONFIG"],
            registry_root=values["AIOPS_CONNECTION_HOME"],
            assert_lock_held=lock.assert_held,
            graph_refresher=refresher,
            combined_bootstrap_generation=os.environ.get(
                "AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION", ""
            ).strip(),
        )
    print(json.dumps(hashed_connections(result), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
