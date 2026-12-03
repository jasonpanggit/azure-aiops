"""The producer and publisher must agree on one durable source root."""

from __future__ import annotations

import asyncio

import pytest

from onboarding.config import ConnectorConfig
from onboarding.paths import connection_dataset_root
from onboarding.runtime import build_connection_ingestion
from ontology_discovery.publisher_cli import PublisherRuntimeConfig
from ontology_discovery.runtime import ProductionRuntimeConfig, build_production_runtime
from ontology_discovery.source_binding import verify_bound_source
from tests.test_ontology_inventory_coverage import (
    CONNECTION,
    _claimed_run,
    _processor_environment,
    _service,
)

SOURCE = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/inventory"


@pytest.mark.parametrize(
    ("connection_id", "slug"),
    [
        ("connection-a", "connection-a"),
        (" team.one/tenant ", "team-one-tenant"),
        ("tenant_123", "tenant_123"),
    ],
)
def test_shared_connection_path_preserves_existing_slug_rules(connection_id, slug):
    from types import SimpleNamespace

    from api.runtime import _connection_dataset_dir
    from onboarding.sync import ConnectionSyncCoordinator

    expected = f"{SOURCE}/connections/{slug}"
    assert connection_dataset_root(SOURCE, connection_id) == expected
    assert _connection_dataset_dir(SOURCE, connection_id) == expected
    assert ConnectionSyncCoordinator.connection_output_dir(
        SimpleNamespace(output_dir=SOURCE),
        SimpleNamespace(connection_id=connection_id),
    ) == expected


def test_shared_connection_path_rejects_empty_slug():
    with pytest.raises(ValueError, match="connection_id"):
        connection_dataset_root(SOURCE, "...")


def _production_environment() -> dict[str, str]:
    return {
        "AIOPS_ONTOLOGY_ENVIRONMENT": "production",
        "AIOPS_CONNECTION_HOME": "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/connections",
        "AIOPS_ONTOLOGY_COMMAND_HOME": "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/commands",
        "AIOPS_ONTOLOGY_STATE_HOME": "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state",
        "AIOPS_ONTOLOGY_DISPATCH_HOME": "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/dispatch",
        "AIOPS_CONNECTOR_OUTPUT_DIR": SOURCE,
        "FOUNDRY_PROJECT_ENDPOINT": "https://example.services.ai.azure.com/api/projects/p",
        "FOUNDRY_ONTOLOGY_AGENT_NAME": "ontology-curator",
        "FOUNDRY_ONTOLOGY_AGENT_VERSION": "7",
        "AIOPS_CONFIG_PATH": "config.yaml",
    }


def _publisher_environment() -> dict[str, str]:
    return {
        "AIOPS_IDENTITY_CLASS": "publisher",
        "AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID": "publisher",
        "AZURE_CLIENT_ID": "publisher",
        "AIOPS_RUNTIME_MODE": "production",
        "AIOPS_CONNECTION_HOME": "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/connections",
        "AIOPS_ONTOLOGY_COMMAND_HOME": "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/commands",
        "AIOPS_ONTOLOGY_DISPATCH_HOME": "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/dispatch",
        "AIOPS_ONTOLOGY_PUBLICATION_HOME": "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/publication",
        "AIOPS_CONNECTOR_OUTPUT_DIR": SOURCE,
        "AIOPS_FABRIC_CONFIG": "fabric.config.yaml",
    }


def test_production_worker_configs_require_the_same_explicit_source_home():
    assert ProductionRuntimeConfig.from_environ(_production_environment()).source_home == SOURCE
    assert PublisherRuntimeConfig.from_env(_publisher_environment()).source_home == SOURCE
    for build, environment in (
        (ProductionRuntimeConfig.from_environ, _production_environment()),
        (PublisherRuntimeConfig.from_env, _publisher_environment()),
    ):
        del environment["AIOPS_CONNECTOR_OUTPUT_DIR"]
        with pytest.raises(ValueError, match="AIOPS_CONNECTOR_OUTPUT_DIR"):
            build(environment)


@pytest.mark.parametrize(
    "source",
    [
        "/tmp/ephemeral",
        "ABFSS://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/inventory",
        "abfss://workspace@other.example/lake/Files/inventory",
        "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state/inside",
        "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/dispatch/nested",
        "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files//inventory",
        "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/inventory?bad=1",
    ],
)
def test_production_source_home_must_be_onelake_and_isolated(source):
    environment = _production_environment()
    environment["AIOPS_CONNECTOR_OUTPUT_DIR"] = source

    with pytest.raises(ValueError, match="AIOPS_CONNECTOR_OUTPUT_DIR"):
        ProductionRuntimeConfig.from_environ(environment)


def test_publisher_rejects_source_overlapping_its_publication_root():
    environment = _publisher_environment()
    environment["AIOPS_CONNECTOR_OUTPUT_DIR"] = (
        "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/publication/source"
    )
    with pytest.raises(ValueError, match="AIOPS_CONNECTOR_OUTPUT_DIR"):
        PublisherRuntimeConfig.from_env(environment)


def test_publisher_rejects_source_overlapping_enabled_drill_root():
    environment = _publisher_environment()
    environment.update(
        {
            "AIOPS_ONTOLOGY_DRILL_ENABLED": "true",
            "AIOPS_ONTOLOGY_DRILL_HOME": SOURCE + "/drill",
        }
    )
    with pytest.raises(ValueError, match="AIOPS_CONNECTOR_OUTPUT_DIR"):
        PublisherRuntimeConfig.from_env(environment)


def test_composition_uses_supplied_source_home_not_ambient_or_baked(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(f"storage:\n  output_dir: {tmp_path / 'baked'}\n")
    environment = _production_environment()
    environment.update(
        {
            "AIOPS_ONTOLOGY_ENVIRONMENT": "validation",
            "AIOPS_CONNECTION_HOME": str(tmp_path / "connections"),
            "AIOPS_ONTOLOGY_COMMAND_HOME": str(tmp_path / "commands"),
            "AIOPS_ONTOLOGY_STATE_HOME": str(tmp_path / "state"),
            "AIOPS_ONTOLOGY_DISPATCH_HOME": str(tmp_path / "dispatch"),
            "AIOPS_CONNECTOR_OUTPUT_DIR": f"  {tmp_path / 'shared-source'}  ",
            "AIOPS_CONFIG_PATH": str(path),
        }
    )
    monkeypatch.setenv("AIOPS_CONNECTOR_OUTPUT_DIR", str(tmp_path / "ambient"))

    class Curator:
        async def propose(self, run, evidence):
            raise AssertionError("composition must not invoke the curator")

    runtime = build_production_runtime(environ=environment, owner="test", curator=Curator())
    assert runtime.processor.connector_config.output_dir == tmp_path / "shared-source"
    asyncio.run(runtime.aclose())


def test_composition_does_not_read_ambient_source_when_injected_env_omits_it(
    tmp_path, monkeypatch
):
    path = tmp_path / "config.yaml"
    path.write_text(f"storage:\n  output_dir: {tmp_path / 'baked'}\n")
    environment = _production_environment()
    environment.update(
        {
            "AIOPS_ONTOLOGY_ENVIRONMENT": "validation",
            "AIOPS_CONNECTION_HOME": str(tmp_path / "connections"),
            "AIOPS_ONTOLOGY_COMMAND_HOME": str(tmp_path / "commands"),
            "AIOPS_ONTOLOGY_STATE_HOME": str(tmp_path / "state"),
            "AIOPS_ONTOLOGY_DISPATCH_HOME": str(tmp_path / "dispatch"),
            "AIOPS_CONFIG_PATH": str(path),
        }
    )
    del environment["AIOPS_CONNECTOR_OUTPUT_DIR"]
    monkeypatch.setenv("AIOPS_CONNECTOR_OUTPUT_DIR", str(tmp_path / "ambient"))

    class Curator:
        async def propose(self, run, evidence):
            raise AssertionError("composition must not invoke the curator")

    runtime = build_production_runtime(environ=environment, owner="test", curator=Curator())
    assert runtime.processor.connector_config.output_dir == tmp_path / "baked"
    asyncio.run(runtime.aclose())


def test_validation_rejects_relative_explicit_source_home(tmp_path):
    environment = _production_environment()
    environment.update(
        {
            "AIOPS_ONTOLOGY_ENVIRONMENT": "validation",
            "AIOPS_CONNECTION_HOME": str(tmp_path / "connections"),
            "AIOPS_ONTOLOGY_COMMAND_HOME": str(tmp_path / "commands"),
            "AIOPS_ONTOLOGY_STATE_HOME": str(tmp_path / "state"),
            "AIOPS_ONTOLOGY_DISPATCH_HOME": str(tmp_path / "dispatch"),
            "AIOPS_CONNECTOR_OUTPUT_DIR": "relative/source",
        }
    )
    with pytest.raises(ValueError, match="absolute path"):
        ProductionRuntimeConfig.from_environ(environment)


def test_producer_and_publisher_resolve_identical_per_connection_root(tmp_path, monkeypatch):
    from onboarding import runtime as onboarding_runtime
    from ontology_discovery import runtime as discovery_runtime

    home = tmp_path / "shared-source"
    monkeypatch.setattr(onboarding_runtime, "build_connection_arg_client", lambda *a: object())
    monkeypatch.setattr(onboarding_runtime, "build_connection_logs_client", lambda *a: None)
    config = ConnectorConfig(output_dir=home, cost_management_enabled=False)
    actual = build_connection_ingestion(config, CONNECTION)
    publisher = PublisherRuntimeConfig(
        roots={},
        fabric_config="unused",
        publisher_client_id="publisher",
        runtime_mode="local",
        capabilities={},
        source_home=str(home),
    )
    assert str(actual.store.document_root) == publisher.source_root_for(CONNECTION.connection_id)

    clock, source, _, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    service = _service(
        home / "connections" / CONNECTION.connection_id,
        source,
        lambda: clock[0],
    )
    monkeypatch.setattr(
        discovery_runtime, "build_connection_ingestion", lambda *a, **k: service
    )
    run = _claimed_run(store, "logical-generation", clock[0])
    asyncio.run(processor(CONNECTION, run))
    dispatch = dispatches.coordinator().list_publish()[0]
    verified = verify_bound_source(
        dispatch["candidate"]["source_binding"],
        connection_id=CONNECTION.connection_id,
        logical_source_generation="logical-generation",
        source_root=publisher.source_root_for(CONNECTION.connection_id),
        now=clock[0],
    )
    assert verified["ingestion_generation"] == dispatch["candidate"]["source_binding"][
        "ingestion_generation"
    ]
