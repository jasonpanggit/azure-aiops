"""Tests for default runtime wiring from the environment."""

from __future__ import annotations

import inspect
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.auth import (
    EntraJwtAuthenticator,
    GatewayOrDirectAuthenticator,
    ManagedIdentityGatewayAuthenticator,
    StaticTokenAuthenticator,
)
from api.exposure_query import ExposureQueryUnavailableError
from api.providers import STALE, ProviderRuntime, ProviderSpec, ProviderValue
from api.runtime import (
    _HYBRID_NETWORK_CACHE_TTL_SECONDS,
    _HYBRID_VULNERABILITY_CACHE_TTL_SECONDS,
    _build_provider_runtime,
    _defender_configuration_adapter,
    _execution_verifier,
    _exposure_generation_window,
    _fabric_remediation_catalog,
    _fabric_remediation_planner,
    _hybrid_network_cache,
    _hybrid_remediation_cache,
    _load_fabric_iq_adapter,
    _load_inventory_read_port,
    _load_network_service,
    _patch_execution_adapter,
    _traffic_analysis_observations,
    _ttl_cached_value,
    aiops_home,
    build_authenticator,
    build_context,
)
from api.scope import Scope
from fabric.dataset_mapper import InventoryDatasetMapper
from intelligence.inventory.normalization import normalize_os_inventory
from intelligence.remediation.execution_verifier import ExecutionVerifier
from onboarding.credentials import KeyVaultSecretWriter
from onboarding.local_seed import (
    DEFAULT_LOCAL_SUBSCRIPTION_ID,
    DEFAULT_LOCAL_TENANT_ID,
    seed_local_environment,
)
from operations.defender_configuration import AzureArmDefenderConfigurationAdapter
from operations.patching.azure_adapter import AzureArmPatchExecutionAdapter
from storage.datasets import DatasetStore as NeutralDatasetStore

TOKENS = '{"demo-token-0123456789abcdef": {"subject": "d@e.com", "grants": [{"role": "admin"}]}}'


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in (
        "AIOPS_API_AUTH",
        "AIOPS_API_TOKENS",
        "AIOPS_API_GATEWAY_GRANTS",
        "AIOPS_CONNECTION_KEY_VAULT",
        "AIOPS_ENTRA_AUDIENCE",
        "AIOPS_ENTRA_REQUIRED_USER_SCOPE",
        "AIOPS_ENTRA_TENANT_ID",
        "AIOPS_INVENTORY_READER_STAGE",
        "AIOPS_DEFENDER_CONFIGURATION_EXECUTION",
        "AIOPS_PATCH_EXECUTION",
        "AZURE_TENANT_ID",
        "AZURE_SP_CLIENT_ID",
        "AZURE_SP_CLIENT_SECRET",
        "TENANT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path / "aiops"))


def test_home_follows_aiops_home(monkeypatch, tmp_path):
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path / "custom"))
    assert aiops_home() == tmp_path / "custom"


def test_governance_aggregate_uses_last_known_good_provider(monkeypatch):
    import api.runtime as runtime_module

    snapshot = object()
    calls = []

    def load():
        calls.append(True)
        if len(calls) > 1:
            raise RuntimeError("refresh failed")
        return snapshot

    providers = ProviderRuntime({"governance": ProviderSpec(loader=load)})
    providers.refresh(force=True)
    providers.refresh(force=True)
    monkeypatch.setattr(runtime_module, "_governance_connections", list)
    monkeypatch.setattr(
        runtime_module,
        "_load_governance_snapshot",
        lambda: pytest.fail("request must not rebuild the aggregate"),
    )

    result = runtime_module._load_governance_generation_snapshot(
        Scope.unrestricted(),
        aggregate_provider=lambda: providers.get("governance", optional=True),
    )

    assert result is snapshot
    assert len(calls) == 2
    assert providers.health(refresh=False)["providers"]["governance"]["state"] == "degraded"


def test_context_wires_governance_to_managed_aggregate(monkeypatch):
    import api.runtime as runtime_module

    snapshot = object()
    providers = ProviderRuntime({"governance": ProviderSpec(loader=lambda: snapshot)})
    providers.refresh(force=True)
    monkeypatch.setattr(runtime_module, "_build_provider_runtime", lambda _: providers)
    monkeypatch.setattr(runtime_module, "_governance_connections", list)
    monkeypatch.setattr(
        runtime_module,
        "_load_governance_snapshot",
        lambda: pytest.fail("request must not rebuild the aggregate"),
    )
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv("AIOPS_API_TOKENS", TOKENS)

    context = build_context()

    assert context.governance_provider() is snapshot
    assert context.governance_generation_provider(Scope.unrestricted()) is snapshot


def _publish_governance_generation(store, *, run_id="g1", datasets=None):
    import api.runtime as runtime_module

    rows = {
        f"entities/{name}": [] for name in runtime_module._GOVERNANCE_ENTITY_DATASETS
    }
    rows["situations/source_status"] = []
    rows.update(datasets or {})
    return store.publish(
        rows,
        {},
        {"runId": run_id, "status": "completed", "startedAt": "2026-01-02T00:00:00Z"},
    )


def test_governance_single_connection_keeps_pinned_generation(monkeypatch, tmp_path):
    import api.runtime as runtime_module

    connection = {"connection_id": "c1", "subscription_id": "s1"}
    store = NeutralDatasetStore(runtime_module._connection_dataset_dir(str(tmp_path), "c1"))
    _publish_governance_generation(
        store, datasets={"entities/RoleAssignment": [{"id": "role", "principalId": "p1"}]}
    )
    resolver_type = runtime_module.GenerationResolver
    reads = []

    class Resolver(resolver_type):
        def resolve(self):
            selected = super().resolve()
            reads.append(selected.generation_id)
            _publish_governance_generation(
                store,
                run_id="g2",
                datasets={"entities/RoleAssignment": [{"id": "new-role"}]},
            )
            return selected

    monkeypatch.setenv("AIOPS_HOME", str(tmp_path))
    monkeypatch.setattr(runtime_module, "_governance_connections", lambda: [connection])
    monkeypatch.setattr(runtime_module, "GenerationResolver", Resolver)
    monkeypatch.setattr(
        runtime_module,
        "InventoryDatasetMapper",
        lambda: pytest.fail("governance must not construct the full mapper"),
    )
    snapshot = runtime_module._load_governance_generation_snapshot(
        Scope.from_mapping({"subscription_connection": ["c1"]}),
        aggregate_provider=lambda: pytest.fail("single connection must stay pinned"),
    )

    assert reads == ["g1"]
    assert snapshot is not None
    assert snapshot.rows("RoleAssignment")[0]["resource_id"] == "role"
    assert snapshot.rows("RoleAssignment")[0]["principalId"] == "p1"
    assert snapshot.rows("RoleAssignment")[0]["subscription_connection"] == "c1"


def test_governance_single_connection_preserves_materialized_ontology(
    monkeypatch, tmp_path
):
    import api.runtime as runtime_module
    import storage.datasets

    connection = {"connection_id": "c1", "subscription_id": "s1"}
    selection = SimpleNamespace(active_generation=str(tmp_path))
    selected = selection
    (tmp_path / "ontology_entities.jsonl").write_text("{}\n")

    class Resolver:
        def __init__(self, _store):
            pass

        def resolve(self):
            return selection

        def read_metadata(self, _name, *, selection):
            return {"startedAt": "2026-01-01"}

        def read_dataset(self, name, *, selection):
            assert name == "ontology_entities"
            assert selection is selected
            return [{"entity_type": "RoleAssignment", "resource_id": "role"}]

    monkeypatch.setattr(runtime_module, "_governance_connections", lambda: [connection])
    monkeypatch.setattr(runtime_module, "GenerationResolver", Resolver)
    monkeypatch.setattr(
        runtime_module,
        "_load_generation_tables",
        lambda *_args: pytest.fail("materialized ontology must not be remapped"),
    )
    monkeypatch.setattr(
        storage.datasets, "DatasetStore", lambda _path: SimpleNamespace(is_remote=False)
    )
    snapshot = runtime_module._load_governance_generation_snapshot(
        Scope.from_mapping({"subscription_connection": ["c1"]})
    )

    assert snapshot is not None
    assert snapshot.rows("RoleAssignment")[0]["resource_id"] == "role"


def test_governance_reads_only_verified_bounded_families(monkeypatch, tmp_path):
    import api.runtime as runtime_module

    connection = {"connection_id": "c1", "subscription_id": "s1"}
    store = NeutralDatasetStore(runtime_module._connection_dataset_dir(str(tmp_path), "c1"))
    _publish_governance_generation(
        store,
        datasets={
            "entities/CostActual": [{"id": "cost", "cost": 42.0}],
            "entities/Unrelated": [{"id": "not-governance"}],
        },
    )
    # An irrelevant, unreadable artifact must not block governance.
    (Path(store.current_generation()) / "entities/Unrelated.jsonl").unlink()
    original = NeutralDatasetStore.read_verified_generation
    reads = []

    def verified(self, generation_id, **kwargs):
        reads.append((generation_id, kwargs))
        return original(self, generation_id, **kwargs)

    monkeypatch.setenv("AIOPS_HOME", str(tmp_path))
    monkeypatch.setattr(runtime_module, "_governance_connections", lambda: [connection])
    monkeypatch.setattr(NeutralDatasetStore, "read_verified_generation", verified)
    monkeypatch.setattr(
        runtime_module,
        "_load_ontology_rows",
        lambda: pytest.fail("aggregate must not load the mapped ontology"),
    )
    monkeypatch.setattr(
        runtime_module,
        "InventoryDatasetMapper",
        lambda: pytest.fail("governance must not construct the full mapper"),
    )
    snapshots = [
        runtime_module._load_governance_snapshot(),
        runtime_module._load_governance_generation_snapshot(
            Scope.from_mapping({"subscription_connection": ["c1"]})
        ),
    ]
    for snapshot in snapshots:
        assert snapshot is not None and snapshot.generation_available
        assert snapshot.rows("CostActual")[0]["cost"] == 42.0
        assert snapshot.rows("Unrelated") == []
    assert len(reads) == 2
    for generation_id, kwargs in reads:
        assert generation_id == "g1"
        assert "entities/Unrelated" not in kwargs["required_datasets"]
        assert kwargs["max_total_bytes"] == runtime_module._MAX_GOVERNANCE_BYTES


@pytest.mark.parametrize("failure", ["corrupt", "missing", "incomplete", "budget"])
def test_governance_unverified_generation_is_unavailable(monkeypatch, tmp_path, failure):
    import api.runtime as runtime_module

    connection = {"connection_id": "c1", "subscription_id": "s1"}
    store = NeutralDatasetStore(runtime_module._connection_dataset_dir(str(tmp_path), "c1"))
    _publish_governance_generation(store)
    generation = Path(store.current_generation())
    if failure == "corrupt":
        (generation / "entities/RoleAssignment.jsonl").write_text('{"id":"injected"}\n')
    elif failure == "missing":
        (generation / "entities/RoleAssignment.jsonl").unlink()
    elif failure == "incomplete":
        manifest_path = generation / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["status"] = "running"
        manifest_path.write_text(json.dumps(manifest))
    else:
        monkeypatch.setattr(runtime_module, "_MAX_GOVERNANCE_BYTES", 1)
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path))
    monkeypatch.setattr(runtime_module, "_governance_connections", lambda: [connection])

    snapshot = runtime_module._load_governance_generation_snapshot(
        Scope.from_mapping({"subscription_connection": ["c1"]})
    )

    assert snapshot is not None and not snapshot.generation_available
    assert any("unavailable" in warning for warning in snapshot.warnings)
    assert runtime_module._load_governance_snapshot() is None


@pytest.mark.parametrize(
    "conflict",
    [
        {"subscriptionId": "foreign"},
        {"connection_id": "foreign"},
        {"assignmentScope": "/subscriptions/foreign/resourceGroups/rg"},
        {"payload_json": {"subscriptionId": "foreign"}},
    ],
)
def test_governance_rejects_foreign_payload_scope(monkeypatch, tmp_path, conflict):
    import api.runtime as runtime_module

    store = NeutralDatasetStore(runtime_module._connection_dataset_dir(str(tmp_path), "c1"))
    _publish_governance_generation(
        store, datasets={"entities/RoleAssignment": [{"id": "role", **conflict}]}
    )
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path))
    monkeypatch.setattr(
        runtime_module, "_governance_connections",
        lambda: [{"connection_id": "c1", "subscription_id": "s1"}],
    )

    snapshot = runtime_module._load_governance_generation_snapshot(
        Scope.from_mapping({"subscription_connection": ["c1"]})
    )

    assert snapshot is not None and not snapshot.generation_available
    assert snapshot.rows("RoleAssignment") == []


def test_governance_verified_empty_and_degraded_sources(monkeypatch, tmp_path):
    import api.runtime as runtime_module

    connection = {"connection_id": "c1", "subscription_id": "s1"}
    store = NeutralDatasetStore(runtime_module._connection_dataset_dir(str(tmp_path), "c1"))
    _publish_governance_generation(store)
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path))
    monkeypatch.setattr(runtime_module, "_governance_connections", lambda: [connection])
    scope = Scope.from_mapping({"subscription_connection": ["c1"]})

    empty = runtime_module._load_governance_generation_snapshot(scope)

    assert empty is not None and empty.generation_available
    assert empty.rows("RoleAssignment") == []
    assert empty.warnings == []
    assert runtime_module._load_governance_snapshot() is not None
    _publish_governance_generation(
        store,
        run_id="g2",
        datasets={
            "situations/source_status": [{
                "source_family": "identity",
                "completeness": "partial",
                "last_success_at": "2026-01-01T00:00:00Z",
            }]
        },
    )

    degraded = runtime_module._load_governance_generation_snapshot(scope)

    assert degraded.generation_available
    assert degraded.observed_at == "2026-01-01T00:00:00Z"
    assert any("identity is partial" in warning for warning in degraded.warnings)
    _publish_governance_generation(
        store,
        run_id="g3",
        datasets={
            "situations/source_status": [{"source_family": "identity", "status": "failed"}]
        },
    )
    assert runtime_module._load_governance_generation_snapshot(scope).observed_at == ""


def test_governance_missing_source_status_is_warned(monkeypatch, tmp_path):
    import api.runtime as runtime_module

    store = NeutralDatasetStore(runtime_module._connection_dataset_dir(str(tmp_path), "c1"))
    store.publish(
        {f"entities/{name}": [] for name in runtime_module._GOVERNANCE_ENTITY_DATASETS},
        {},
        {"runId": "g1", "status": "completed"},
    )
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path))
    monkeypatch.setattr(
        runtime_module, "_governance_connections",
        lambda: [{"connection_id": "c1", "subscription_id": "s1"}],
    )

    snapshot = runtime_module._load_governance_snapshot()

    assert snapshot is not None and snapshot.generation_available
    assert any("not proven clean" in warning for warning in snapshot.warnings)


def test_governance_scoped_reader_excludes_foreign_inactive_and_unsynced_connections(
    monkeypatch, tmp_path
):
    import api.runtime as runtime_module

    connections = [
        {"connection_id": "c1", "subscription_id": "s1"},
        {"connection_id": "c2", "subscription_id": "s2"},
        {"connection_id": "inactive", "subscription_id": "s1", "is_active": False},
        {"connection_id": "unsynced", "subscription_id": "s1"},
    ]
    for connection in connections[:3]:
        store = NeutralDatasetStore(runtime_module._connection_dataset_dir(
            str(tmp_path), connection["connection_id"]
        ))
        _publish_governance_generation(
            store, datasets={"entities/Resource": [{"id": connection["connection_id"]}]}
        )
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path))
    monkeypatch.setattr(runtime_module, "_governance_connections", lambda: connections)

    snapshot = runtime_module._load_governance_generation_snapshot(
        Scope.from_mapping({"subscription": ["s1"]})
    )

    assert [row["id"] for row in snapshot.rows("Resource")] == ["c1"]
    assert snapshot.observed_at == "2026-01-02T00:00:00Z"
    assert any("unsynced" in warning for warning in snapshot.warnings)
    assert {row["connection_id"] for row in snapshot.connections} == {
        "c1", "inactive", "unsynced"
    }
    for connection_id in ("inactive", "unsynced"):
        unavailable = runtime_module._load_governance_generation_snapshot(
            Scope.from_mapping({"subscription_connection": [connection_id]})
        )
        assert not unavailable.generation_available
        assert unavailable.rows("Resource") == []


def test_governance_real_aggregate_refresh_retains_last_known_good(monkeypatch, tmp_path):
    import api.runtime as runtime_module

    store = NeutralDatasetStore(runtime_module._connection_dataset_dir(str(tmp_path), "c1"))
    _publish_governance_generation(store)
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path))
    monkeypatch.setattr(
        runtime_module, "_governance_connections",
        lambda: [{"connection_id": "c1", "subscription_id": "s1"}],
    )
    providers = ProviderRuntime({
        "governance": ProviderSpec(loader=runtime_module._load_governance_snapshot)
    })
    providers.refresh(force=True)
    snapshot = providers.get("governance")
    (Path(store.current_generation()) / "entities/Resource.jsonl").unlink()

    providers.refresh(force=True)

    assert providers.get("governance") is snapshot
    assert providers.health(refresh=False)["providers"]["governance"]["state"] == "degraded"


def test_governance_single_connection_reads_seeded_ingestion_generation(
    monkeypatch, tmp_path
):
    import api.runtime as runtime_module

    fixture = tmp_path / "scoped-arg.json"
    fixture.write_text(
        Path("tests/fixtures/mock_arg_responses.json").read_text()
        .replace("sub-1", DEFAULT_LOCAL_SUBSCRIPTION_ID)
        .replace("tenant-1", DEFAULT_LOCAL_TENANT_ID)
    )
    seeded = seed_local_environment(root=tmp_path, fixture=fixture)
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path))
    monkeypatch.setattr(
        runtime_module, "_governance_connections", lambda: [seeded["connection"]]
    )
    monkeypatch.setattr(
        runtime_module,
        "InventoryDatasetMapper",
        lambda: pytest.fail("seeded governance must not construct the full mapper"),
    )
    scope = Scope.from_mapping({
        "subscription_connection": ["local-demo"],
        "subscription": [DEFAULT_LOCAL_SUBSCRIPTION_ID],
        "business_service": ["Demo"],
        "environment": ["local"],
    })

    aggregate = runtime_module._load_governance_snapshot()
    scoped = runtime_module._load_governance_generation_snapshot(scope)

    assert aggregate is not None
    assert scoped is not None
    aggregate = aggregate.scoped(scope)
    scoped = scoped.scoped(scope)
    assert aggregate.rows("VirtualMachine")
    assert scoped.rows("VirtualMachine") == aggregate.rows("VirtualMachine")
    assert scoped.rows("AdvisorRecommendation") == aggregate.rows("AdvisorRecommendation")
    assert all(
        row["subscription_id"] == DEFAULT_LOCAL_SUBSCRIPTION_ID
        and row["business_service"] == "Demo"
        and row["environment"] == "local"
        for row in scoped.rows("VirtualMachine")
    )


def test_inventory_read_port_selects_active_product_before_compatibility(monkeypatch):
    import api.runtime as runtime_module

    monkeypatch.setenv(runtime_module.ENV_INVENTORY_READER_STAGE, "default-on")
    fabric_runtime = object()
    product_port = object()
    monkeypatch.setattr(
        runtime_module, "_fabric_runtime_from_environment", lambda: fabric_runtime
    )
    monkeypatch.setattr(
        runtime_module,
        "_load_inventory_product_read_port",
        lambda value: product_port if value is fabric_runtime else None,
    )
    monkeypatch.setattr(
        runtime_module,
        "_load_inventory_service",
        lambda: pytest.fail("active product must not fall back to compatibility"),
    )

    assert _load_inventory_read_port() is product_port


def test_inventory_read_port_defaults_to_compatibility_despite_product_pointer(
    monkeypatch,
):
    import api.runtime as runtime_module

    service = object()
    monkeypatch.setattr(
        runtime_module,
        "_load_inventory_product_read_port",
        lambda _: pytest.fail("default-off must not select the product"),
    )
    monkeypatch.setattr(runtime_module, "_load_inventory_service", lambda: service)

    assert _load_inventory_read_port(None).service is service


def test_inventory_read_port_selected_product_never_falls_back(monkeypatch):
    import api.runtime as runtime_module
    from intelligence.inventory.query_adapter import InventoryQueryUnavailableError

    monkeypatch.setenv(runtime_module.ENV_INVENTORY_READER_STAGE, "default-on")
    monkeypatch.setattr(
        runtime_module, "_load_inventory_product_read_port", lambda _: None
    )
    monkeypatch.setattr(
        runtime_module,
        "_load_inventory_service",
        lambda: pytest.fail("selected product must not fall back"),
    )
    with pytest.raises(InventoryQueryUnavailableError, match="no active product"):
        _load_inventory_read_port(None)


def test_inventory_reader_canary_requires_server_owned_subscriptions(monkeypatch, tmp_path):
    import api.runtime as runtime_module
    from onboarding.service import SubscriptionOnboardingService

    monkeypatch.setenv(runtime_module.ENV_INVENTORY_READER_STAGE, "canary")
    with pytest.raises(ValueError, match="CANARY_SCOPES"):
        _build_provider_runtime(SubscriptionOnboardingService(tmp_path))
    for invalid in ("*", '["*"]', '[""]', "{}", "[1]"):
        monkeypatch.setenv(runtime_module.ENV_INVENTORY_CANARY_SCOPES, invalid)
        with pytest.raises(ValueError, match="CANARY_SCOPES"):
            runtime_module._inventory_reader_selector()
    monkeypatch.setenv(runtime_module.ENV_INVENTORY_CANARY_SCOPES, '["SUB-A"]')
    selector = runtime_module._inventory_reader_selector()
    assert selector.canary_subscriptions == frozenset({"sub-a"})


def test_inventory_runtime_selects_canary_only_after_comparison(monkeypatch):
    import api.runtime as runtime_module
    from api.scope import Scope
    from intelligence.inventory.query_adapter import InventoryShadowReport

    monkeypatch.setenv(runtime_module.ENV_INVENTORY_READER_STAGE, "canary")
    monkeypatch.setenv(runtime_module.ENV_INVENTORY_CANARY_SCOPES, '["sub-a"]')
    local, product = object(), object()
    monkeypatch.setattr(runtime_module, "_load_inventory_service", lambda: local)
    monkeypatch.setattr(
        runtime_module, "_compare_inventory_product",
        lambda _runtime, _scope, _service, **_kwargs: (product, InventoryShadowReport(())),
    )
    port = _load_inventory_read_port(None)
    from intelligence.inventory.rollout import select_inventory_reader

    assert select_inventory_reader(
        port.selector, Scope.from_mapping({"subscription": ["sub-a"]}),
        port.local, port.compare, port.report_unavailable,
    ) is product
    assert select_inventory_reader(
        port.selector, Scope.from_mapping({"subscription": ["sub-b"]}),
        port.local, port.compare, port.report_unavailable,
    ).service is local


def test_staged_inventory_product_initialization_retries_and_reuses_reader(monkeypatch):
    import api.runtime as runtime_module
    from intelligence.inventory.query_adapter import InventoryQueryUnavailableError

    product = object()
    attempts = []

    def load(_runtime):
        attempts.append(True)
        return None if len(attempts) == 1 else product

    monkeypatch.setattr(runtime_module, "_load_inventory_product_read_port", load)
    provider = runtime_module._cached_inventory_product_provider(None)
    with pytest.raises(InventoryQueryUnavailableError):
        provider()
    assert provider() is product
    assert provider() is product
    assert len(attempts) == 2


def test_exposure_generation_window_reports_unavailable_without_a_generation(
    monkeypatch,
) -> None:
    import api.runtime as runtime_module

    class _EmptyDocumentStore:
        def __init__(self, root: str) -> None:
            del root

        def read(self, name: str) -> dict:
            del name
            return {}

    monkeypatch.setattr(runtime_module, "OneLakeDocumentStore", _EmptyDocumentStore)
    monkeypatch.setattr(runtime_module, "_load_exposure_read_port", lambda: None)

    with pytest.raises(
        ExposureQueryUnavailableError,
        match="Exposure readable generation is unavailable",
    ):
        _exposure_generation_window()


def test_exposure_generation_window_reads_api_home_pointer(
    monkeypatch,
    tmp_path,
) -> None:
    from fabric_pipelines.vulnerability_pipeline import (
        EXPOSURE_GOLD_POINTER_DOCUMENT,
    )
    from storage.onelake_documents import OneLakeDocumentStore

    monkeypatch.setenv("AIOPS_HOME", str(tmp_path))
    OneLakeDocumentStore(tmp_path).write(
        EXPOSURE_GOLD_POINTER_DOCUMENT,
        {
            "readable_generation_id": "exposure-gold-7",
            "retained_generations": {
                "exposure-gold-6": {
                    "retain_until": "2026-09-15T00:00:00+00:00"
                }
            },
        },
        expected_revision=0,
    )

    window = _exposure_generation_window()

    assert window.active_generation == "exposure-gold-7"
    assert set(window.retained_generations) == {"exposure-gold-6"}


def test_fabric_providers_share_generation_cache_key_without_snapshot_preflight(
    monkeypatch,
) -> None:
    import api.runtime as runtime_module

    class _Service:
        def semantic_version(self) -> str:
            return "semantic-generation-7"

        def semantic_snapshot(self) -> dict:
            raise AssertionError("provider wrapper must not pre-read the full snapshot")

    class _Runtime:
        service = _Service()

        def semantic_engine(self) -> object:
            return type(
                "_Semantic",
                (),
                {
                    "freshness": "2026-09-08T00:00:00Z",
                    "knowledge_version": "semantic-generation-7",
                },
            )()

    class _PolicyStore:
        def revision_or_raise(self) -> int:
            return 11

    monkeypatch.setattr(runtime_module, "_fabric_is_configured", lambda: True)
    monkeypatch.setattr(
        runtime_module,
        "_fabric_runtime_from_environment",
        lambda: _Runtime(),
    )
    monkeypatch.setattr(runtime_module, "_network_policy_store", _PolicyStore)

    providers = _build_provider_runtime(object())
    semantic = providers.specs["semantic"].loader()

    assert isinstance(semantic, ProviderValue)
    assert semantic.ontology_version == "semantic-generation-7"
    assert providers.specs["remediation_catalog"].required is True
    assert providers.specs["remediation"].required is False
    for name in (
        "semantic",
        "semantic_graph",
        "vulnerability",
        "exposure_query",
        "incidents",
        "remediation_catalog",
        "remediation",
        "change",
    ):
        assert providers.specs[name].cache_key is not None
        assert providers.specs[name].cache_key() == (
            "fabric-generation",
            "semantic-generation-7",
        )
    assert providers.specs["network"].cache_key is not None
    assert providers.specs["network"].cache_key() == (
        "fabric-generation",
        "semantic-generation-7",
        "network-policy",
        11,
    )


def test_fabric_runtime_shares_semantic_engine_with_graph_provider(
) -> None:
    from fabric.runtime import FabricRuntime

    class Service:
        semantic_snapshot_calls = 0
        semantic_graph_snapshot_calls = 0

        def semantic_version(self) -> str:
            return "semantic-generation-7"

        def semantic_snapshot(self) -> dict:
            self.semantic_snapshot_calls += 1
            return {
                "entities": [],
                "relationships": [],
                "inventory": [],
                "compliance": [],
                "security": [],
                "cost": [],
                "knowledge_version": "semantic-generation-7",
                "freshness": "2026-09-10T00:00:00Z",
                "ontology_synchronized_at": "2026-09-10T00:00:00Z",
            }

        def semantic_graph_snapshot(self) -> dict:
            self.semantic_graph_snapshot_calls += 1
            raise AssertionError("graph provider must not rebuild the shared graph")

    service = Service()
    runtime = FabricRuntime(
        config=None,  # type: ignore[arg-type]
        workspace={},
        lakehouse={},
        service=service,  # type: ignore[arg-type]
    )

    semantic = runtime.semantic_engine()
    semantic.indexes.inventory["resource-1"] = {"status": "running"}
    semantic.indexes.compliance["resource-1"] = {"compliant": True}
    semantic.indexes.security["resource-1"].append({"severity": "High"})
    semantic.indexes.cost["resource-1"].append({"cost": 1.0})
    graph = runtime.semantic_graph_engine()

    assert graph is not semantic
    assert graph.indexes.entities is semantic.indexes.entities
    assert graph.indexes.relationships is semantic.indexes.relationships
    assert semantic.indexes.inventory
    assert semantic.indexes.compliance
    assert semantic.indexes.security
    assert semantic.indexes.cost
    assert graph.indexes.inventory == {}
    assert graph.indexes.compliance == {}
    assert dict(graph.indexes.security) == {}
    assert dict(graph.indexes.cost) == {}
    assert runtime.semantic_graph_engine() is graph
    assert service.semantic_snapshot_calls == 1
    assert service.semantic_graph_snapshot_calls == 0


def test_fabric_remediation_provider_rejects_empty_governed_catalog() -> None:
    planner = SimpleNamespace(
        opportunities=SimpleNamespace(catalog=[]),
        generator=SimpleNamespace(
            approvals=SimpleNamespace(policies=[])
        ),
    )
    runtime = SimpleNamespace(
        operations_agent=lambda: SimpleNamespace(remediation_planner=planner)
    )

    with pytest.raises(RuntimeError, match="Governed remediation catalog is empty"):
        _fabric_remediation_planner(runtime)


def test_fabric_remediation_provider_accepts_complete_governed_catalog(
    monkeypatch,
) -> None:
    import api.runtime as runtime_module

    planner = SimpleNamespace(
        opportunities=SimpleNamespace(catalog=[{"action_id": "action"}]),
        generator=SimpleNamespace(
            approvals=SimpleNamespace(policies=[{"policy_id": "policy"}])
        ),
    )
    runtime = SimpleNamespace(
        operations_agent=lambda: SimpleNamespace(remediation_planner=planner)
    )
    monkeypatch.setattr(
        runtime_module,
        "_attach_defender_correlator",
        lambda candidate, _runtime: candidate,
    )

    assert _fabric_remediation_planner(runtime) is planner


def test_fabric_remediation_catalog_readiness_is_lightweight() -> None:
    runtime = SimpleNamespace(
        service=SimpleNamespace(
            remediation_planning_snapshot=lambda: {
                "inventory": [],
                "action_catalog": [{"action_id": "action"}],
                "approval_policies": [{"policy_id": "policy"}],
            }
        )
    )

    assert _fabric_remediation_catalog(runtime) == {
        "action_count": 1,
        "policy_count": 1,
    }


def test_fabric_remediation_catalog_readiness_rejects_empty_tables() -> None:
    runtime = SimpleNamespace(
        service=SimpleNamespace(
            remediation_planning_snapshot=lambda: {
                "inventory": [],
                "action_catalog": [],
                "approval_policies": [],
            }
        )
    )

    with pytest.raises(RuntimeError, match="Governed remediation catalog is empty"):
        _fabric_remediation_catalog(runtime)


def test_disabled_fabric_remediation_is_not_required(
    monkeypatch, tmp_path
) -> None:
    import api.runtime as runtime_module

    config = tmp_path / "fabric.yaml"
    config.write_text(
        """
fabric:
  auth:
    mode: managed_identity
  workspace_id: test-workspace
  lakehouse_id: test-lakehouse
  remediation: false
"""
    )
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG", str(config))
    monkeypatch.setattr(runtime_module, "_fabric_is_configured", lambda: True)

    providers = _build_provider_runtime(object())

    assert providers.specs["remediation"].configured is False
    assert providers.specs["remediation"].required is False
    assert providers.specs["remediation_catalog"].configured is False
    assert providers.specs["remediation_catalog"].required is False


def test_managed_network_provider_analyzes_ingested_flow_observations(
    monkeypatch,
) -> None:
    import api.runtime as runtime_module
    import fabric.dataset_mapper as dataset_mapper_module
    from network.design import NetworkDesignPolicy

    vnet_id = (
        "/subscriptions/sub-a/resourceGroups/rg/providers/"
        "Microsoft.Network/virtualNetworks/vnet-a"
    )
    subnet_id = f"{vnet_id}/subnets/default"
    flow = dataset_mapper_module._relationship_row(
        {
            "relationshipId": "flow-1",
            "subjectId": vnet_id,
            "objectId": subnet_id,
            "predicate": "trafficObserved",
            "attributes": {"dataSource": "traffic_analytics"},
        },
        {},
        "run-1",
    )

    class _PolicyStore:
        def read_with_revision_or_raise(self):
            return NetworkDesignPolicy(), 3

    monkeypatch.setattr(
        runtime_module,
        "_load_ontology_rows",
        lambda: (
            [
                {
                    "entity_type": "VNet",
                    "resource_id": vnet_id,
                    "name": "vnet-a",
                    "payload_json": "{}",
                },
                {
                    "entity_type": "Subnet",
                    "resource_id": subnet_id,
                    "name": "default",
                    "payload_json": json.dumps({"vnetId": vnet_id}),
                },
            ],
            [flow],
            "2026-09-06T00:00:00Z",
        ),
    )
    monkeypatch.setattr(
        runtime_module,
        "_network_policy_store",
        lambda: _PolicyStore(),
    )

    service = _load_network_service()

    assert service is not None
    assert service.flow_log_provenance == {
        "state": "analyzed",
        "observed_flow_count": 1,
    }
    assert _traffic_analysis_observations([flow]) == (
        {
            **flow,
            "attributes": {"dataSource": "traffic_analytics"},
            "subject_id": vnet_id.casefold(),
            "object_id": subnet_id.casefold(),
        },
    )


def test_managed_network_provider_normalizes_persisted_flow_relationships(
    monkeypatch,
    tmp_path,
) -> None:
    import api.runtime as runtime_module
    from network.design import NetworkDesignPolicy

    snapshot = tmp_path / "current"
    (snapshot / "relationships").mkdir(parents=True)
    (snapshot / "manifest.json").write_text(
        json.dumps({"startedAt": "2026-09-06T00:00:00Z"}),
        encoding="utf-8",
    )
    rule_id = "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Network/networkSecurityGroups/nsg/securityRules/allow-web"
    relationship = {
        "relationshipId": "flow-1",
        "subjectId": "flow:endpoint",
        "objectId": rule_id,
        "predicate": "trafficObserved",
        "attributes": {
            "dataSource": "traffic_analytics",
            "allowedVsObserved": "allowed_and_observed",
        },
    }
    (snapshot / "relationships" / "relationships.jsonl").write_text(
        json.dumps(relationship) + "\n",
        encoding="utf-8",
    )
    persisted = InventoryDatasetMapper().load(
        snapshot,
        "sync-run",
    )["silver_resource_relationships"]

    observations = _traffic_analysis_observations(persisted)

    assert observations is not None
    assert observations[0]["subject_id"] == "flow:endpoint"
    assert observations[0]["object_id"] == rule_id.casefold()
    assert observations[0]["attributes"] == relationship["attributes"]

    class _PolicyStore:
        def read_with_revision_or_raise(self):
            return NetworkDesignPolicy(), 3

    monkeypatch.setattr(
        runtime_module,
        "_load_ontology_rows",
        lambda: (
            [
                {
                    "entity_type": "VNet",
                    "resource_id": "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet-a",
                    "name": "vnet-a",
                    "payload_json": "{}",
                }
            ],
            persisted,
            "2026-09-06T00:00:00Z",
        ),
    )
    monkeypatch.setattr(
        runtime_module,
        "_network_policy_store",
        lambda: _PolicyStore(),
    )

    service = _load_network_service()

    assert service is not None
    assert service.flow_log_provenance == {
        "state": "analyzed",
        "observed_flow_count": 1,
    }


def test_azure_patch_runtime_shares_credential_with_execution_verifier(
    monkeypatch,
) -> None:
    credential = object()
    monkeypatch.setenv("AIOPS_PATCH_EXECUTION", "azure")
    monkeypatch.setattr("api.runtime._azure_patch_credential", lambda: credential)

    adapter = _patch_execution_adapter()
    verifier = _execution_verifier()

    assert isinstance(adapter, AzureArmPatchExecutionAdapter)
    assert isinstance(verifier, ExecutionVerifier)
    assert adapter._credential is credential
    assert verifier._credential is credential


def test_azure_patch_credential_prefers_service_principal_over_managed_identity(
    monkeypatch,
) -> None:
    """A configured subscription-connection SPN should win over DefaultAzureCredential.

    The managed identity may lack RBAC grants (e.g. Arc ``installPatches``)
    that the subscription's onboarding service principal already has, so
    patch execution must prefer the SPN when both are available.
    """
    import api.runtime as runtime_module

    monkeypatch.setattr(runtime_module, "_PATCH_EXECUTION_CREDENTIAL", runtime_module._UNSET)
    monkeypatch.setenv("AIOPS_PATCH_EXECUTION", "azure")
    monkeypatch.setenv("AZURE_TENANT_ID", "tenant-x")
    monkeypatch.setenv("AZURE_SP_CLIENT_ID", "client-x")
    monkeypatch.setenv("AZURE_SP_CLIENT_SECRET", "secret-x")

    def _fail_default_credential():
        raise AssertionError("DefaultAzureCredential should not be used when SPN is configured")

    monkeypatch.setattr(
        "azure.identity.DefaultAzureCredential",
        _fail_default_credential,
    )

    credential = runtime_module._azure_patch_credential()

    from azure.identity import ClientSecretCredential

    assert isinstance(credential, ClientSecretCredential)


def test_azure_patch_credential_falls_back_to_managed_identity_without_spn(
    monkeypatch,
) -> None:
    import api.runtime as runtime_module

    monkeypatch.setattr(runtime_module, "_PATCH_EXECUTION_CREDENTIAL", runtime_module._UNSET)
    monkeypatch.setenv("AIOPS_PATCH_EXECUTION", "azure")
    for name in ("AZURE_TENANT_ID", "AZURE_SP_CLIENT_ID", "AZURE_SP_CLIENT_SECRET", "TENANT_ID"):
        monkeypatch.delenv(name, raising=False)

    sentinel = object()
    monkeypatch.setattr(
        "azure.identity.DefaultAzureCredential",
        lambda: sentinel,
    )

    credential = runtime_module._azure_patch_credential()

    assert credential is sentinel


def test_azure_defender_configuration_runtime_shares_verifier_credential(
    monkeypatch,
) -> None:
    credential = object()
    monkeypatch.setenv("AIOPS_DEFENDER_CONFIGURATION_EXECUTION", "azure")
    monkeypatch.setattr(
        "api.runtime._azure_defender_configuration_credential",
        lambda: credential,
    )

    adapter = _defender_configuration_adapter()
    verifier = _execution_verifier()

    assert isinstance(adapter, AzureArmDefenderConfigurationAdapter)
    assert isinstance(verifier, ExecutionVerifier)
    assert adapter._credential is credential
    assert verifier._credential is credential


def test_default_auth_mode_requires_configured_tokens():
    with pytest.raises(RuntimeError, match="AIOPS_API_TOKENS"):
        build_authenticator()


def test_token_mode_requires_tokens(monkeypatch):
    """Refuse to start an API that cannot authenticate anyone."""
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    with pytest.raises(RuntimeError, match="AIOPS_API_TOKENS"):
        build_authenticator()


def test_token_mode_rejects_malformed_json(monkeypatch):
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv("AIOPS_API_TOKENS", "not json")
    with pytest.raises(RuntimeError, match="valid JSON"):
        build_authenticator()


def test_token_mode_builds_principals(monkeypatch):
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv("AIOPS_API_TOKENS", TOKENS)
    assert isinstance(build_authenticator(), StaticTokenAuthenticator)


def test_gateway_mode_requires_explicit_grants(monkeypatch):
    monkeypatch.setenv("AIOPS_API_AUTH", "gateway")
    with pytest.raises(RuntimeError, match="AIOPS_API_GATEWAY_GRANTS"):
        build_authenticator()


def test_gateway_mode_builds_a_resolver(monkeypatch):
    monkeypatch.setenv("AIOPS_API_AUTH", "gateway")
    monkeypatch.delenv("AIOPS_WORKLOAD_AUTH_MODE", raising=False)
    monkeypatch.setenv(
        "AIOPS_API_GATEWAY_GRANTS",
        '{"d@e.com": [{"role": "reader", "scope": {"subscription": ["sub-1"]}}]}',
    )
    monkeypatch.setenv("AIOPS_ENTRA_TENANT_ID", "tenant-id")
    monkeypatch.setenv("AIOPS_ENTRA_AUDIENCE", "api://aiops")

    monkeypatch.setattr("api.runtime.ManagedIdentityVerifier.from_environment", lambda _: object())

    # APIM fronts only the MCP route, so gateway mode must still accept the
    # direct Entra tokens the browser sends to every other route.
    authenticator = build_authenticator()
    assert isinstance(authenticator, GatewayOrDirectAuthenticator)
    assert isinstance(authenticator.gateway, ManagedIdentityGatewayAuthenticator)
    assert isinstance(authenticator.direct, EntraJwtAuthenticator)


def test_gateway_mode_refuses_to_start_without_entra_identity(monkeypatch):
    """Gateway mode without Entra config would 401 every browser request.

    That is the misconfiguration that locked the web app out of the whole
    API, so it must fail loudly at startup rather than silently at runtime.
    """
    monkeypatch.setenv("AIOPS_API_AUTH", "gateway")
    monkeypatch.setenv(
        "AIOPS_API_GATEWAY_GRANTS",
        '{"d@e.com": [{"role": "reader"}]}',
    )
    monkeypatch.delenv("AIOPS_ENTRA_TENANT_ID", raising=False)
    monkeypatch.delenv("AIOPS_ENTRA_AUDIENCE", raising=False)
    monkeypatch.setattr("api.runtime.ManagedIdentityVerifier.from_environment", lambda _: object())

    with pytest.raises(RuntimeError, match="AIOPS_ENTRA_TENANT_ID"):
        build_authenticator()


def test_entra_mode_requires_identity_and_builds_validator(monkeypatch):
    monkeypatch.setenv("AIOPS_API_AUTH", "entra")
    monkeypatch.setenv("AIOPS_ENTRA_TENANT_ID", "tenant-id")
    monkeypatch.setenv("AIOPS_ENTRA_AUDIENCE", "api://aiops")
    monkeypatch.setenv(
        "AIOPS_API_GATEWAY_GRANTS",
        '{"d@e.com": [{"role": "reader"}]}',
    )

    assert isinstance(build_authenticator(), EntraJwtAuthenticator)


@pytest.mark.parametrize("mode", ["entra", "gateway"])
def test_authenticator_uses_configured_user_scope_in_both_modes(monkeypatch, mode):
    monkeypatch.setenv("AIOPS_API_AUTH", mode)
    monkeypatch.setattr("api.runtime.ManagedIdentityVerifier.from_environment", lambda _: object())
    monkeypatch.setenv("AIOPS_ENTRA_TENANT_ID", "tenant-id")
    monkeypatch.setenv("AIOPS_ENTRA_AUDIENCE", "api://aiops")
    monkeypatch.setenv("AIOPS_ENTRA_REQUIRED_USER_SCOPE", "api://aiops/Records.Read")
    monkeypatch.setenv(
        "AIOPS_API_GATEWAY_GRANTS", '{"d@e.com": [{"role": "reader"}]}'
    )

    authenticator = build_authenticator()
    direct = authenticator.direct if mode == "gateway" else authenticator
    assert direct.required_user_scope == "Records.Read"

    monkeypatch.setenv("AIOPS_ENTRA_REQUIRED_USER_SCOPE", "api://wrong/Records.Read")
    with pytest.raises(ValueError, match="required delegated API scope is invalid"):
        build_authenticator()


def test_unknown_auth_mode_fails_loudly(monkeypatch):
    monkeypatch.setenv("AIOPS_API_AUTH", "anonymous")
    with pytest.raises(RuntimeError, match="Unknown"):
        build_authenticator()


def test_token_context_has_no_semantic_snapshot(monkeypatch):
    """Absent any synced connection data, the provider must say so (return
    None) rather than report an empty estate as if it were real data."""
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv("AIOPS_API_TOKENS", TOKENS)
    context = build_context()
    assert context.semantic_provider is not None
    assert context.semantic_provider() is None


def test_context_wires_key_vault_secret_writer(monkeypatch):
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv("AIOPS_API_TOKENS", TOKENS)
    monkeypatch.setenv("AIOPS_CONNECTION_KEY_VAULT", "kv-aiops-example")

    context = build_context()

    assert isinstance(context.onboarding.secret_writer, KeyVaultSecretWriter)
    assert context.onboarding.secret_writer.vault_name == "kv-aiops-example"


def test_factory_with_no_context_serves_requests(monkeypatch):
    """`uvicorn --factory api.app:create_app` must work, not 500 on every call."""
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv("AIOPS_API_TOKENS", TOKENS)
    client = TestClient(create_app(), raise_server_exceptions=False)

    assert client.get("/health").json()["status"] == "ok"

    unauthenticated = client.get("/api/v1/subscription-connections")
    assert unauthenticated.status_code == 401
    # Regression: the secret scrubber used to redact this prose.
    assert "[REDACTED]" not in unauthenticated.json()["error"]["message"]

    listed = client.get(
        "/api/v1/subscription-connections",
        headers={"Authorization": "Bearer demo-token-0123456789abcdef"},
    )
    assert listed.status_code == 200
    assert listed.json()["data"] == []


def test_context_loads_local_seeded_snapshot(monkeypatch, tmp_path):
    home = tmp_path / "aiops-local"
    seed_local_environment(root=home, fixture="tests/fixtures/mock_arg_responses.json")
    monkeypatch.setenv("AIOPS_HOME", str(home))
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv("AIOPS_API_TOKENS", TOKENS)
    monkeypatch.setenv("AIOPS_RUNTIME_MODE", "demo")

    context = build_context()

    assert context.semantic_provider is not None
    assert context.provider_runtime is not None
    context.provider_runtime.refresh(force=True)
    assert context.semantic_provider() is not None
    assert context.network_provider is not None
    assert context.network_provider() is not None


def test_ttl_cached_value_reuses_within_ttl_and_rebuilds_after_expiry():
    cache: dict[tuple[str, tuple[str, ...]], tuple[float, object]] = {}
    key = ("root", ("sub-1",))
    build_calls = {"count": 0}

    def build() -> object:
        build_calls["count"] += 1
        return object()

    first = _ttl_cached_value(cache, key, ttl_seconds=30, now=1_000.0, build=build)
    second = _ttl_cached_value(cache, key, ttl_seconds=30, now=1_010.0, build=build)

    assert first is second
    assert build_calls["count"] == 1

    third = _ttl_cached_value(cache, key, ttl_seconds=30, now=1_031.0, build=build)

    assert third is not first
    assert build_calls["count"] == 2


def test_ttl_cached_value_starts_ttl_after_slow_build_completes():
    cache: dict[tuple[str, tuple[str, ...]], tuple[float, object]] = {}
    key = ("root", ("sub-1",))
    build_calls = {"count": 0}

    def build() -> object:
        build_calls["count"] += 1
        return object()

    first = _ttl_cached_value(
        cache,
        key,
        ttl_seconds=30,
        now=1_000.0,
        build=build,
        completion_clock=lambda: 1_045.0,
    )
    second = _ttl_cached_value(
        cache,
        key,
        ttl_seconds=30,
        now=1_050.0,
        build=build,
    )

    assert first is second
    assert build_calls["count"] == 1
    assert cache[key][0] == 1_045.0


def test_hybrid_network_cache_starts_ttl_after_slow_arg_query(
    monkeypatch,
) -> None:
    import api.runtime as runtime_module

    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv("AIOPS_API_TOKENS", TOKENS)
    _hybrid_network_cache.clear()
    clock = [1_000.0]
    query_calls = 0

    def query(_self, _spec, *, subscription_ids):
        nonlocal query_calls
        query_calls += 1
        assert subscription_ids == [DEFAULT_LOCAL_SUBSCRIPTION_ID]
        clock[0] = 1_045.0
        return type(
            "Observation",
            (),
            {"rows": (), "observed_at": "2026-09-08T00:00:00Z"},
        )()

    context = build_context()
    assert context.hybrid_network_provider is not None

    monkeypatch.setattr(runtime_module.time, "time", lambda: clock[0])
    monkeypatch.setattr(
        runtime_module.ConnectionScopedLiveResourceProvider,
        "query",
        query,
    )

    context.hybrid_network_provider([DEFAULT_LOCAL_SUBSCRIPTION_ID])
    clock[0] = 1_200.0
    context.hybrid_network_provider([DEFAULT_LOCAL_SUBSCRIPTION_ID])

    assert _HYBRID_NETWORK_CACHE_TTL_SECONDS >= 300
    assert query_calls == 1


def test_ttl_cached_value_serializes_concurrent_builds_for_same_key():
    """WR-05 regression: `_ttl_cached_value` had no locking at all, so two
    genuinely concurrent callers racing the same cache key (exactly how
    Starlette's worker thread pool dispatches two in-flight requests for
    `hybrid_remediation`) could each miss the cache, each build their own
    value, and each overwrite the other's write -- so a caller later in the
    *same* request could observe a different object than an earlier caller
    in that request resolved moments before. This proves same-key concurrent
    callers now serialize on one build and all observe the identical cached
    object, deterministically -- via an Event gate, not a sleep/timing race.
    """
    cache: dict[tuple[str, tuple[str, ...]], tuple[float, object]] = {}
    key = ("root", ("sub-1",))
    build_calls = {"count": 0}
    build_entered = threading.Event()
    release_build = threading.Event()

    def build() -> object:
        build_calls["count"] += 1
        # Signal that this call is genuinely inside the critical section
        # (holding the per-key lock) before the second caller is started,
        # then hold the lock open until the test explicitly releases it --
        # giving a broken (unlocked) implementation every opportunity to
        # let the second caller build its own competing value concurrently.
        build_entered.set()
        assert release_build.wait(timeout=5), "build() was never released"
        return object()

    def call() -> object:
        return _ttl_cached_value(cache, key, ttl_seconds=30, now=1_000.0, build=build)

    first_result: list[object] = []
    first_thread = threading.Thread(target=lambda: first_result.append(call()))
    first_thread.start()

    assert build_entered.wait(timeout=5), "first caller never entered build()"

    second_result: list[object] = []
    second_thread = threading.Thread(target=lambda: second_result.append(call()))
    second_thread.start()

    # The second caller must block behind the first caller's in-flight
    # build rather than starting a competing build of its own -- proving
    # the two calls serialize on the same per-key lock instead of racing.
    second_thread.join(timeout=0.2)
    assert second_thread.is_alive(), (
        "second caller did not block behind the in-flight build for the same key"
    )

    release_build.set()
    first_thread.join(timeout=5)
    second_thread.join(timeout=5)
    assert not first_thread.is_alive()
    assert not second_thread.is_alive()

    # Exactly one build happened for the racing key, and every concurrent
    # caller -- plus the cache entry itself -- observed that identical
    # object, not two competing values with one silently clobbering the
    # other.
    assert build_calls["count"] == 1
    assert first_result and second_result
    assert first_result[0] is second_result[0]
    assert cache[key][1] is first_result[0]


def test_ttl_cached_value_does_not_serialize_unrelated_keys():
    """WR-05 design guard: locking must be scoped per `(cache, key)`, not a
    single module-wide lock, so a slow build in flight for one key (e.g. one
    subscription scope) never blocks a concurrent caller resolving a
    *different* key (a different subscription scope, or a different
    TTL-cache family dict entirely) that has nothing to do with it."""
    cache: dict[tuple[str, tuple[str, ...]], tuple[float, object]] = {}
    key_a = ("root", ("sub-a",))
    key_b = ("root", ("sub-b",))

    entered_a = threading.Event()
    entered_b = threading.Event()
    release = threading.Event()

    def build_a() -> object:
        entered_a.set()
        assert release.wait(timeout=5), "build_a() was never released"
        return object()

    def build_b() -> object:
        entered_b.set()
        assert release.wait(timeout=5), "build_b() was never released"
        return object()

    thread_a = threading.Thread(
        target=lambda: _ttl_cached_value(
            cache, key_a, ttl_seconds=30, now=1_000.0, build=build_a
        )
    )
    thread_b = threading.Thread(
        target=lambda: _ttl_cached_value(
            cache, key_b, ttl_seconds=30, now=1_000.0, build=build_b
        )
    )
    thread_a.start()
    thread_b.start()

    # If both keys serialized on one shared lock, the second thread would
    # never reach its own build() until the first released -- which would
    # deadlock this assertion (and, in production, would mean one slow
    # subscription scope's cache miss stalls every unrelated scope's
    # request). Both entering proves the two keys did not contend.
    assert entered_a.wait(timeout=5), "build_a() never entered while build_b() was pending"
    assert entered_b.wait(timeout=5), "build_b() never entered while build_a() was pending"

    release.set()
    thread_a.join(timeout=5)
    thread_b.join(timeout=5)
    assert not thread_a.is_alive()
    assert not thread_b.is_alive()


def test_hybrid_remediation_provider_resolves_one_generation_per_request_window(
    monkeypatch, tmp_path,
):
    """D-03/WR-07: scope validation and execution construction both resolve
    ``hybrid_remediation`` -- caching it here is sufficient for both paths
    (operations.py::_require's remediation branch and
    runtime.py::_execution_service_for_scope's _planner_for_scope) to observe
    the same LiveRemediationPlanner/PlanRepository generation."""
    # WR-02: isolate AIOPS_HOME like every other build_context()-based test in
    # this file (e.g. test_context_loads_local_seeded_snapshot above). The
    # module-level _hybrid_remediation_cache is a process-wide singleton keyed
    # on (str(aiops_home()), subscription_ids) that outlives this test; without
    # a unique root, this test's fake, empty-exposure planner would be written
    # into the shared cache under the real default root key and could leak
    # into any other test resolving hybrid_remediation for the same default
    # root within the shared 30s TTL window.
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path / "aiops"))
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv("AIOPS_API_TOKENS", TOKENS)

    # No live ARG round trip: the object identity under test is the planner
    # hybrid_remediation resolves and caches, not the vulnerability data it
    # wraps, so the vulnerability builder is faked out entirely.
    class _FakeVulnerabilityService:
        freshness = "2026-01-01T00:00:00Z"

        def asset_exposures(self, scope=None):
            return []

    monkeypatch.setattr(
        "api.runtime.live_vulnerability_service",
        lambda *args, **kwargs: _FakeVulnerabilityService(),
    )

    context = build_context()
    assert context.hybrid_remediation_provider is not None

    subscription_ids = [DEFAULT_LOCAL_SUBSCRIPTION_ID]
    first = context.hybrid_remediation_provider(subscription_ids)
    second = context.hybrid_remediation_provider(subscription_ids)

    assert first is second

    # Rewrite the cached timestamp to simulate the TTL having elapsed --
    # equivalent to monkeypatching time.time() but touches only this one
    # cache entry rather than every other TTL-cached provider in the module.
    cache_key = (str(aiops_home()), tuple(subscription_ids))
    cached_at, cached_value = _hybrid_remediation_cache[cache_key]
    _hybrid_remediation_cache[cache_key] = (
        cached_at - _HYBRID_VULNERABILITY_CACHE_TTL_SECONDS - 1,
        cached_value,
    )

    third = context.hybrid_remediation_provider(subscription_ids)

    assert third is not first


def test_hybrid_remediation_provider_serializes_concurrent_callers_for_same_key(
    monkeypatch, tmp_path,
):
    """WR-05, exercised at the production integration point the review cited
    ("two threads racing hybrid_remediation on the same key"): two
    genuinely concurrent callers -- exactly how Starlette's worker thread
    pool would dispatch operations.py::_require's remediation branch and
    runtime.py::_execution_service_for_scope's _planner_for_scope for two
    in-flight requests -- must resolve to the exact same
    LiveRemediationPlanner object for the same (root, subscription-set) key,
    with the underlying vulnerability builder invoked exactly once, not
    twice with one silently clobbering the other's cache write.
    """
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path / "aiops"))
    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv("AIOPS_API_TOKENS", TOKENS)

    build_calls = {"count": 0}
    build_entered = threading.Event()
    release_build = threading.Event()

    class _FakeVulnerabilityService:
        freshness = "2026-01-01T00:00:00Z"

        def asset_exposures(self, scope=None):
            return []

    def _fake_live_vulnerability_service(*args, **kwargs):
        build_calls["count"] += 1
        # Signal (and then hold open) the in-flight build window so the
        # second concurrent caller is started while the first is still
        # inside the build -- deterministically forcing the overlap a
        # broken (unlocked) implementation would mishandle, rather than
        # hoping a timing race exposes it.
        build_entered.set()
        assert release_build.wait(timeout=5), "vulnerability builder was never released"
        return _FakeVulnerabilityService()

    monkeypatch.setattr(
        "api.runtime.live_vulnerability_service",
        _fake_live_vulnerability_service,
    )

    context = build_context()
    subscription_ids = [DEFAULT_LOCAL_SUBSCRIPTION_ID]

    first_result: list[object] = []
    first_thread = threading.Thread(
        target=lambda: first_result.append(
            context.hybrid_remediation_provider(subscription_ids)
        )
    )
    first_thread.start()
    assert build_entered.wait(timeout=5), "first caller never entered the builder"

    second_result: list[object] = []
    second_thread = threading.Thread(
        target=lambda: second_result.append(
            context.hybrid_remediation_provider(subscription_ids)
        )
    )
    second_thread.start()

    # The second concurrent caller must block behind the first caller's
    # in-flight build instead of resolving its own competing
    # LiveRemediationPlanner -- proving the two same-key callers serialize
    # on the fix's per-key lock rather than racing the shared cache dict.
    second_thread.join(timeout=0.2)
    assert second_thread.is_alive(), (
        "second concurrent hybrid_remediation caller did not block behind "
        "the in-flight build for the same key"
    )

    release_build.set()
    first_thread.join(timeout=5)
    second_thread.join(timeout=5)
    assert not first_thread.is_alive()
    assert not second_thread.is_alive()

    # Exactly one build happened for the racing key, and both concurrent
    # callers resolved the identical LiveRemediationPlanner object.
    assert build_calls["count"] == 1
    assert first_result and second_result
    assert first_result[0] is second_result[0]


def test_configured_fabric_iq_loader_returns_governed_adapter(monkeypatch):
    class FakeService:
        def ontology_query(self, question, *, entity=""):
            return {"answer": question, "entity": entity}

    class FakeRuntime:
        service = FakeService()

    monkeypatch.setenv("AIOPS_ENABLE_FABRIC_IQ", "true")
    monkeypatch.setattr("api.runtime._fabric_runtime_from_environment", lambda: FakeRuntime())
    adapter = _load_fabric_iq_adapter()
    assert adapter is not None
    result = adapter.run("relationships", {"subject": "network"}, Scope.from_mapping({}))
    assert result.status == "ok"
    assert result.data["metadata"]["identity_authority"] is False
    # The runtime answers from the OneLake ontology projection, not from a
    # Fabric IQ query surface, so a citation must not claim Fabric IQ.
    assert result.data["metadata"]["provenance"] == "onelake-ontology-projection"
    assert result.data["metadata"]["source"] == "onelake-ontology-projection"


def test_inventory_runtime_loader_reads_active_generation_metadata(
    monkeypatch, tmp_path
):
    home = tmp_path / "aiops"
    fixture = json.loads(
        Path("tests/fixtures/mock_inventory_arg.json").read_text(encoding="utf-8")
    )
    observations, statuses = normalize_os_inventory(
        {
            "inventory_native_vm_os": fixture["inventory_native_vm_os"][:1],
        },
        "2026-08-25T12:00:00+00:00",
        run_id="runtime-inventory-run",
        requested_scope={"subscription": ["sub-a"]},
    )
    NeutralDatasetStore(home).publish(
        {
            "inventory/os_observations": observations,
            "inventory/source_status": statuses,
        },
        {},
        {
            "runId": "runtime-inventory-run",
            "startedAt": "2026-08-25T12:00:00Z",
            "queryVersion": "inventory-os-v1",
            "status": "completed",
        },
    )
    monkeypatch.setenv("AIOPS_HOME", str(home))

    from api.runtime import _load_inventory_service

    service = _load_inventory_service()
    assert service is not None
    assert service.generation_id == "runtime-inventory-run"
    assert service.observed_at == "2026-08-25T12:00:00Z"


def test_inventory_runtime_marks_old_generation_stale_without_erasing_rows(
    monkeypatch, tmp_path
):
    home = tmp_path / "aiops"
    fixture = json.loads(
        Path("tests/fixtures/mock_inventory_arg.json").read_text(encoding="utf-8")
    )
    observations, statuses = normalize_os_inventory(
        {"inventory_native_vm_os": fixture["inventory_native_vm_os"][:1]},
        "2026-08-20T12:00:00+00:00",
        run_id="stale-inventory-run",
        requested_scope={"subscription": ["sub-a"]},
    )
    NeutralDatasetStore(home).publish(
        {
            "inventory/os_observations": observations,
            "inventory/source_status": statuses,
        },
        {},
        {
            "runId": "stale-inventory-run",
            "startedAt": "2026-08-20T12:00:00Z",
            "queryVersion": "inventory-os-v1",
            "status": "completed",
        },
    )
    monkeypatch.setenv("AIOPS_HOME", str(home))

    from api.runtime import _load_inventory_service

    service = _load_inventory_service()
    assert service is not None
    runtime = ProviderRuntime(
        {"inventory": ProviderSpec(lambda: service)},
        stale_after_hours=24,
        clock=lambda: datetime(2026, 8, 25, 12, 0, tzinfo=UTC),
    )

    health = runtime.refresh(force=True)

    assert health["providers"]["inventory"]["state"] == STALE
    assert runtime.get("inventory").snapshot.observations


def test_attach_live_defender_correlator_wires_planner_when_service_available() -> None:
    from intelligence.remediation.plan_repository import PlanRepository
    from semantic.live_operations import LiveRemediationPlanner

    class _FakeVulnerabilityService:
        freshness = "2026-01-01T00:00:00Z"

        def asset_exposures(self, scope=None):
            return [{"asset_id": "vm-1", "name": "vm-1"}]

        def defender_posture(self, scope=None):
            return []

        def security_alerts(self, scope=None, **kwargs):
            return []

        def defender_attack_paths_for_scope(self, scope=None):
            return []

        def secure_score_controls(self, scope=None):
            return []

        def defender_overview(self, scope=None):
            return {"coverage": {}}

    from api.runtime import _attach_live_defender_correlator

    service = _FakeVulnerabilityService()
    planner = LiveRemediationPlanner(service, repository=PlanRepository())

    result = _attach_live_defender_correlator(planner, service)

    assert result is planner
    assert planner.defender_correlator is not None
    assert planner.defender_correlator.cases() == []


def test_attach_live_defender_correlator_noop_without_service() -> None:
    from api.runtime import _attach_live_defender_correlator
    from intelligence.remediation.plan_repository import PlanRepository
    from semantic.live_operations import LiveRemediationPlanner

    planner = LiveRemediationPlanner(None, repository=PlanRepository())

    result = _attach_live_defender_correlator(planner, None)

    assert result is planner
    assert getattr(planner, "defender_correlator", None) is None


def test_live_planner_maps_patchable_defender_recommendation_to_governed_plan() -> None:
    from intelligence.remediation.plan_repository import PlanRepository
    from semantic.live_operations import LiveRemediationPlanner

    class _Service:
        freshness = "2026-01-01T00:00:00Z"

        def asset_exposures(self, scope=None):
            return [{
                "asset_id": "/subscriptions/s/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm",
                "name": "vm",
                "missing_kbs": ["KB123"],
                "defender_recommendations": ["Update vulnerable package"],
                "defender_patchable": True,
                "priority_score": 90,
                "finding_count": 1,
                "finding_ids": ["assessment-1"],
            }]

    planner = LiveRemediationPlanner(_Service(), repository=PlanRepository())
    plan = planner.generate_plans()["plans"][0]

    assert plan["defender_mapping"]["status"] == "mapped"
    assert plan["defender_mapping"]["missing_kbs"] == ["KB123"]
    assert plan["action_id"] == "controlled-patch-recovery"
    assert plan["execution_authorized"] is False


def test_live_planner_keeps_unmappable_defender_recommendation_manual_review() -> None:
    from intelligence.remediation.plan_repository import PlanRepository
    from semantic.live_operations import LiveRemediationPlanner

    class _Service:
        freshness = "2026-01-01T00:00:00Z"

        def asset_exposures(self, scope=None):
            return [{
                "asset_id": "vm-1",
                "name": "vm-1",
                "missing_kbs": [],
                "defender_recommendations": ["Review configuration"],
                "defender_patchable": False,
                "finding_count": 1,
                "finding_ids": ["assessment-1"],
            }]

    planner = LiveRemediationPlanner(_Service(), repository=PlanRepository())
    plan = planner.generate_plans()["plans"][0]

    assert plan["defender_mapping"]["status"] == "manual_review"
    assert plan["action_id"] == "defender-manual-review"


def test_health_and_ready_are_status_only_without_loader_io(monkeypatch, tmp_path):
    import api.app as app_module
    from api.dependencies import ApiContext
    from api.rbac import Authorizer, Principal
    from api.telemetry import ApiTelemetry
    from fabric.sql_endpoint import FabricSqlReader
    from onboarding.service import SubscriptionOnboardingService
    from semantic.semantic_engine import SemanticEngine

    calls = []
    now = [0.0]

    def load_provider():
        calls.append("provider")
        return object()

    def load_metadata():
        calls.append("metadata")
        return {}

    runtime = ProviderRuntime(
        {"semantic": ProviderSpec(loader=load_provider)},
        metadata_loader=load_metadata,
        refresh_interval_seconds=1,
        monotonic=lambda: now[0],
    )
    runtime.refresh(force=True)
    calls.clear()
    now[0] = 60.0
    monkeypatch.setattr(app_module, "_start_background_refresh", lambda *_args: None)
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "onboarding"),
        authenticator=StaticTokenAuthenticator({"unused-test-token": Principal("test")}),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
        provider_runtime=runtime,
    )

    def forbidden_io(*_args, **_kwargs):
        raise AssertionError("health probes must not perform model or storage I/O")

    monkeypatch.setattr(InventoryDatasetMapper, "load", forbidden_io)
    monkeypatch.setattr(FabricSqlReader, "query", forbidden_io)
    monkeypatch.setattr(NeutralDatasetStore, "read_dataset", forbidden_io)
    monkeypatch.setattr(SemanticEngine, "from_rows", forbidden_io)
    client = TestClient(create_app(context), raise_server_exceptions=False)
    health = client.get("/health")
    ready = client.get("/ready")

    assert health.status_code == 200 and health.json()["semantic_snapshot_loaded"]
    assert ready.status_code == 200 and ready.json()["semantic_snapshot_loaded"]
    red = "WAVE0_RED: status-only runtime not implemented"
    if calls:
        pytest.fail(red)


class _OntologyHealthSql:
    def __init__(self, rows, columns=("timestamp",)):
        import sqlite3

        self.endpoint = SimpleNamespace(schema="main")
        self.columns = columns
        self.available = True
        self.error = None
        self.queries = []
        self.connection = sqlite3.connect(":memory:")
        self.connection.create_collation(
            "Latin1_General_100_BIN2_UTF8", lambda a, b: (a > b) - (a < b)
        )
        self.connection.create_function(
            "DATALENGTH", 1,
            lambda value: len(value.encode("utf-8")) if value is not None else None,
        )
        column_sql = ", ".join(f"[{name}] TEXT" for name in columns)
        self.connection.execute(f"CREATE TABLE ontology_health ({column_sql})")
        placeholders = ", ".join("?" for _ in columns)
        self.connection.executemany(
            f"INSERT INTO ontology_health VALUES ({placeholders})",
            [tuple(row.get(name) for name in columns) for row in rows],
        )

    def table_exists(self, table):
        assert table == "ontology_health"
        return self.available

    def column_names(self, table):
        assert table == "ontology_health"
        return set(self.columns)

    def query(self, sql, *, max_rows):
        assert max_rows == 1
        self.queries.append(sql)
        if self.error is not None:
            raise self.error
        cursor = self.connection.execute(sql.replace("COUNT_BIG(*)", "COUNT(*)"))
        return [dict(zip((column[0] for column in cursor.description), row, strict=True))
                for row in cursor.fetchall()]


def _ontology_fabric(reader, *, version=7):
    class Delta:
        def version(self, uri):
            assert uri == "ontology/health"
            return version

        def read(self, *_args, **_kwargs):
            pytest.fail("metadata must not read an unbounded table")

        def read_batches(self, *_args, **_kwargs):
            pytest.fail("metadata must not scan Delta health history")

    return SimpleNamespace(service=SimpleNamespace(
        delta=Delta(),
        sql_reader=reader,
        onelake=SimpleNamespace(table_uri=lambda layer, name: f"{layer}/{name}"),
        ontology_health=lambda: pytest.fail("unbounded health read"),
    ), semantic_engine=lambda: pytest.fail("metadata must not build a semantic model"))


def test_fabric_metadata_uses_loaded_semantic_and_bounded_health_source():
    from api.runtime import _runtime_metadata

    reader = _OntologyHealthSql([
        {"timestamp": "2026-01-01T00:00:00Z"},
        {"timestamp": "2026-01-03T00:00:00Z"},
    ])
    fabric = _ontology_fabric(reader)
    onboarding = SimpleNamespace(registry=SimpleNamespace(list=lambda: [
        SimpleNamespace(sync_state=SimpleNamespace(last_successful_sync_at="2026-01-02")),
        SimpleNamespace(sync_state=SimpleNamespace(last_successful_sync_at="2026-01-04")),
    ]))
    semantic = SimpleNamespace(
        knowledge_version="semantic-loaded",
        freshness="2026-01-05T00:00:00Z",
    )
    assert _runtime_metadata(onboarding, lambda: semantic, lambda: fabric) == {
        "ontology_version": "semantic-loaded",
        "freshness": "2026-01-05T00:00:00Z",
        "last_discovery_run": "2026-01-04",
        "last_ontology_publication": "2026-01-03T00:00:00Z",
    }
    assert len(reader.queries) == 1


def test_demo_metadata_uses_loaded_semantic_without_loading_snapshot(monkeypatch):
    import api.runtime as runtime_module

    monkeypatch.setattr(
        runtime_module, "_load_semantic_snapshot",
        lambda: pytest.fail("metadata must not load a semantic snapshot"),
    )
    onboarding = SimpleNamespace(registry=SimpleNamespace(list=list))
    semantic = SimpleNamespace(knowledge_version="demo", freshness="demo-freshness")
    assert runtime_module._runtime_metadata(onboarding, lambda: semantic, None) == {
        "ontology_version": "demo",
        "freshness": "demo-freshness",
        "last_discovery_run": "",
        "last_ontology_publication": "demo-freshness",
    }
    assert runtime_module._runtime_metadata(onboarding, lambda: None, None) == {
        "ontology_version": "",
        "freshness": "",
        "last_discovery_run": "",
        "last_ontology_publication": "",
    }


def test_publication_sql_failure_retains_last_known_good_metadata(caplog):
    from api.runtime import _runtime_metadata

    reader = _OntologyHealthSql([{"timestamp": "2026-01-01"}])
    fabric = _ontology_fabric(reader)
    onboarding = SimpleNamespace(registry=SimpleNamespace(list=list))
    semantic = SimpleNamespace(knowledge_version="loaded", freshness="2026-01-02")
    providers = ProviderRuntime(
        {"semantic": ProviderSpec(lambda: semantic)},
        metadata_loader=lambda: _runtime_metadata(
            onboarding, lambda: providers.get("semantic", optional=True), lambda: fabric
        ),
    )
    original = providers.refresh(force=True)
    reader.error = ConnectionError("SQL endpoint unavailable")
    current = providers.refresh(force=True)
    assert current["last_ontology_publication"] == original["last_ontology_publication"]
    assert current["ontology_version"] == "loaded"
    assert current["degraded_reason"] == "runtime metadata refresh failed"
    assert "ConnectionError: SQL endpoint unavailable" in caplog.text


def test_publication_rejects_ambiguous_blank_timestamp():
    from api.runtime import _load_publication_status

    reader = _OntologyHealthSql(
        [
            {"timestamp": "", "synchronized_at": "first"},
            {"timestamp": "", "synchronized_at": "second"},
        ],
        columns=("timestamp", "synchronized_at"),
    )
    fabric = _ontology_fabric(reader)
    with pytest.raises(RuntimeError, match="ambiguous"):
        _load_publication_status(fabric)


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ({"timestamp": "", "synchronized_at": "sync", "published_at": "pub"}, "sync"),
        ({"timestamp": "", "synchronized_at": "", "published_at": "pub"}, "pub"),
        ({"timestamp": "", "synchronized_at": "", "published_at": ""}, ""),
        ({"timestamp": "", "synchronized_at": " ", "published_at": "pub"}, " "),
        ({"timestamp": "", "synchronized_at": None, "published_at": "pub"}, "pub"),
    ],
)
def test_publication_preserves_health_timestamp_fallbacks(row, expected):
    from api.runtime import _load_publication_status

    reader = _OntologyHealthSql(
        [row], columns=("timestamp", "synchronized_at", "published_at")
    )
    assert _load_publication_status(_ontology_fabric(reader)) == expected


def test_publication_uses_timestamp_instead_of_unrelated_fallbacks():
    from api.runtime import _load_publication_status

    reader = _OntologyHealthSql(
        [
            {"timestamp": "", "synchronized_at": "old"},
            {"timestamp": "2026-01-03", "synchronized_at": "other"},
        ],
        columns=("timestamp", "synchronized_at"),
    )
    assert _load_publication_status(_ontology_fabric(reader)) == "2026-01-03"


def test_publication_status_does_not_limit_accumulated_history():
    from api.runtime import _load_publication_status

    reader = _OntologyHealthSql(
        [{"timestamp": f"2026-{index:04d}"} for index in range(1500)]
    )
    assert _load_publication_status(_ontology_fabric(reader)) == "2026-1499"
    assert len(reader.queries) == 1


def test_publication_status_reports_missing_sql_and_tables():
    from api.runtime import _load_publication_status

    assert _load_publication_status(_ontology_fabric(None, version=None)) == ""
    with pytest.raises(RuntimeError, match="SQL reader is unavailable"):
        _load_publication_status(_ontology_fabric(None))
    reader = _OntologyHealthSql([{"timestamp": "2026-01-01"}])
    reader.available = False
    with pytest.raises(RuntimeError, match="SQL table is unavailable"):
        _load_publication_status(_ontology_fabric(reader))
    reader = _OntologyHealthSql([{"published_at": "2026-01-01"}], ("published_at",))
    with pytest.raises(RuntimeError, match="timestamp column is unavailable"):
        _load_publication_status(_ontology_fabric(reader))
    with pytest.raises(RuntimeError, match="no visible rows"):
        _load_publication_status(_ontology_fabric(_OntologyHealthSql([])))


def test_provider_runtime_metadata_does_not_reload_fabric_semantic(monkeypatch):
    import api.runtime as runtime_module

    calls = []
    semantic = SimpleNamespace(knowledge_version="loaded", freshness="2026-01-02")
    fabric = _ontology_fabric(_OntologyHealthSql([{"timestamp": "2026-01-01"}]))
    fabric.service.semantic_version = lambda: "loaded"

    fail = False

    def semantic_engine():
        calls.append("semantic")
        if fail:
            raise RuntimeError("semantic refresh failed")
        return semantic

    fabric.semantic_engine = semantic_engine
    monkeypatch.setattr(runtime_module, "_fabric_is_configured", lambda: True)
    monkeypatch.setattr(runtime_module, "_fabric_runtime_from_environment", lambda: fabric)
    onboarding = SimpleNamespace(registry=SimpleNamespace(list=list))
    providers = _build_provider_runtime(onboarding)
    providers.specs = {"semantic": providers.specs["semantic"]}

    health = providers.refresh(force=True)

    assert calls == ["semantic"]
    assert health["ontology_version"] == "loaded"
    assert health["freshness"] == "2026-01-02"
    assert health["last_ontology_publication"] == "2026-01-01"
    fail = True
    health = providers.refresh(force=True)
    assert calls == ["semantic", "semantic"]
    assert providers.get("semantic") is semantic
    assert health["providers"]["semantic"]["state"] == "degraded"
    assert health["ontology_version"] == "loaded"
    assert health["freshness"] == "2026-01-02"


def test_disabled_compatibility_mode_rejects_snapshot_mapping(monkeypatch, tmp_path):
    import api.runtime as runtime_module
    from fabric.telemetry import FabricMetrics

    class MapperInvoked(Exception):
        pass

    def forbidden_mapper():
        raise MapperInvoked

    mode_env = getattr(
        runtime_module,
        "ENV_INVENTORY_COMPATIBILITY_READER_MODE",
        "AIOPS_INVENTORY_COMPATIBILITY_READER_MODE",
    )
    monkeypatch.delenv(mode_env, raising=False)
    monkeypatch.setattr(runtime_module, "InventoryDatasetMapper", forbidden_mapper)
    red = "WAVE0_RED: compatibility gate not implemented"
    try:
        runtime_module._load_snapshot_tables()
    except MapperInvoked:
        pytest.fail(red)
    except (RuntimeError, ValueError) as exc:
        assert "compatib" in str(exc).casefold()
    else:
        pytest.fail(red)

    monkeypatch.setenv("AIOPS_API_AUTH", "token")
    monkeypatch.setenv("AIOPS_API_TOKENS", TOKENS)
    monkeypatch.setenv(mode_env, "invalid-compatibility-mode")
    try:
        runtime_module.build_context()
    except (RuntimeError, ValueError) as exc:
        assert "compatib" in str(exc).casefold()
    else:
        pytest.fail(red)

    monkeypatch.setattr(runtime_module, "InventoryDatasetMapper", InventoryDatasetMapper)
    home = tmp_path / "sensitive-scope-id"
    seed_local_environment(root=home, fixture="tests/fixtures/mock_arg_responses.json")
    monkeypatch.setenv("AIOPS_HOME", str(home))
    metrics_method = FabricMetrics.record_compatibility_reader_use
    metric_signature = inspect.signature(metrics_method)
    metric_events = []
    mapper_calls = []
    original_load = InventoryDatasetMapper.load

    def record_metric(self, *args, **kwargs):
        bound = metric_signature.bind(self, *args, **kwargs)
        metric_events.append(
            {name: value for name, value in bound.arguments.items() if name != "self"}
        )

    def record_mapping(self, *args, **kwargs):
        mapper_calls.append(True)
        return original_load(self, *args, **kwargs)

    monkeypatch.setattr(FabricMetrics, "record_compatibility_reader_use", record_metric)
    monkeypatch.setattr(InventoryDatasetMapper, "load", record_mapping)
    for mode in ("local", "test", "rollback"):
        metric_events.clear()
        mapper_calls.clear()
        monkeypatch.setenv(mode_env, mode)
        cache = getattr(runtime_module, "_snapshot_tables_cache", None)
        if cache is not None:
            cache.pop(str(home), None)
        tables, freshness = runtime_module._load_snapshot_tables()
        assert isinstance(tables, list)
        assert isinstance(freshness, str)
        assert len(mapper_calls) == len(metric_events) == 1
        assert set(metric_events[0]) == {"mode", "provider", "outcome"}
        assert metric_events[0]["mode"] == mode
        assert all(
            isinstance(value, str)
            and len(value) <= 32
            and value.replace("_", "").replace("-", "").isalnum()
            for value in metric_events[0].values()
        )
        assert "sensitive" not in repr(metric_events)


def test_compatibility_telemetry_rejects_unbounded_dimensions():
    from fabric.telemetry import FabricMetrics

    red = "WAVE0_RED: compatibility gate not implemented"
    if not hasattr(FabricMetrics, "record_compatibility_reader_use"):
        pytest.fail(red)

    class Instrument:
        def __init__(self):
            self.records = []

        def add(self, value, attributes=None):
            self.records.append((value, dict(attributes or {})))

        def record(self, value, attributes=None):
            self.records.append((value, dict(attributes or {})))

    class Meter:
        def __init__(self):
            self.instruments = []

        def create_counter(self, _name, **_kwargs):
            instrument = Instrument()
            self.instruments.append(instrument)
            return instrument

        def create_histogram(self, _name, **_kwargs):
            return self.create_counter(_name, **_kwargs)

    meter = Meter()
    metrics = FabricMetrics(meter=meter)
    safe = {"mode": "local", "provider": "inventory", "outcome": "success"}
    metrics.record_compatibility_reader_use(**safe)
    records = [record for instrument in meter.instruments for record in instrument.records]
    assert records == [(1, safe)]

    for dimension in safe:
        unsafe = {**safe, dimension: "/subscriptions/sensitive-scope-id"}
        try:
            metrics.record_compatibility_reader_use(**unsafe)
        except (TypeError, ValueError):
            pass
        records = [record for instrument in meter.instruments for record in instrument.records]
        assert "sensitive-scope-id" not in repr(records)
        assert all(set(attributes) == set(safe) for _, attributes in records)


@pytest.mark.parametrize("fails", [False, True])
def test_snapshot_mapping_records_closed_compatibility_outcome(monkeypatch, fails):
    import api.runtime as runtime_module

    events = []
    metrics = SimpleNamespace(
        record_compatibility_reader_use=lambda **event: events.append(event)
    )
    monkeypatch.setattr(runtime_module, "_compatibility_reader_metrics", lambda: metrics)
    selection = SimpleNamespace(active_generation="private-generation")
    store = SimpleNamespace(is_remote=False)

    def load(*_args, **_kwargs):
        if fails:
            raise RuntimeError("private-error")
        return {"rows": []}

    mapper = SimpleNamespace(load=load)
    if fails:
        with pytest.raises(RuntimeError, match="private-error"):
            runtime_module._load_generation_tables(
                store, mapper, "private-run", selection=selection
            )
    else:
        runtime_module._load_generation_tables(
            store, mapper, "private-run", selection=selection
        )
    assert events == [{
        "mode": "legacy",
        "provider": "snapshot",
        "outcome": "failure" if fails else "success",
    }]
