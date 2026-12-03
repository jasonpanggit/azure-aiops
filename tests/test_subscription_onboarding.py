from __future__ import annotations

import dataclasses
import inspect
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from api.routers.connections import sync_connection
from onboarding import runtime as onboarding_runtime
from onboarding.credentials import (
    ChainedSecretProvider,
    CredentialResolver,
    EnvironmentSecretProvider,
    KeyVaultSecretProvider,
    KeyVaultSecretWriter,
    SecretNotFoundError,
    default_secret_provider,
    redact_mapping,
)
from onboarding.metadata import BusinessMetadata
from onboarding.registry import (
    ConnectionRegistry,
    DuplicateConnectionError,
    RegistryConflictError,
)
from onboarding.runtime import build_connection_ingestion
from onboarding.service import OnboardingError, SubscriptionOnboardingService
from onboarding.sync import ConnectionSyncCoordinator
from onboarding.validation import (
    CONNECTION_CHECKS,
    ArgConnectionProbe,
    ConnectionValidator,
)
from ontology.subscription_connection import (
    ConnectionHealth,
    SubscriptionConnection,
    SyncState,
)

TENANT = "11111111-1111-1111-1111-111111111111"
SUBSCRIPTION = "22222222-2222-2222-2222-222222222222"
CLIENT = "33333333-3333-3333-3333-333333333333"


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now = self.now + timedelta(**kwargs)


class FakeProbe:
    def __init__(self, failures: set[str] | None = None, auth_error: str = "") -> None:
        self.failures = failures or set()
        self.auth_error = auth_error
        self.queries: list[str] = []

    def authenticate(self, connection):
        if self.auth_error:
            raise RuntimeError(self.auth_error)
        return "token acquired"

    def query(self, connection, query: str):
        self.queries.append(query)
        for name in self.failures:
            if _query_marker(name) in query:
                raise RuntimeError(f"AuthorizationFailed for {name}")
        return [{"id": "/subscriptions/x/resource"}]


def _query_marker(check: str) -> str:
    return {
        "subscription_reachability": "microsoft.resources/subscriptions",
        "arg_read": "Resources | project id",
        "network_resource_read": "microsoft.network/",
        "patch_update_read": "patchassessmentresources",
        "advisor_read": "advisorresources",
        "resource_changes_read": "resourcechanges",
    }[check]


class FakeIngestion:
    def __init__(self, manifest=None, error: str = "") -> None:
        self.manifest = manifest or {
            "queryVersion": "1.0.0",
            "datasets": {"entities/resource": {"rowCount": 7}},
        }
        self.error = error
        self.calls = 0

    def run(self):
        self.calls += 1
        if self.error:
            raise RuntimeError(self.error)
        return self.manifest


class FakeSecretWriter:
    def __init__(self) -> None:
        self.stored: list[tuple[str, str]] = []

    def store(self, *, connection_id: str, secret_value: str) -> str:
        self.stored.append((connection_id, secret_value))
        return f"keyvault://kv-aiops-example-test/secrets/aiops-conn-{connection_id}/v1"


def build_service(
    tmp_path: Path,
    *,
    probe: FakeProbe | None = None,
    ingestion: FakeIngestion | None = None,
    clock: FakeClock | None = None,
    env: dict[str, str] | None = None,
    secret_writer: FakeSecretWriter | None = None,
) -> SubscriptionOnboardingService:
    the_clock = clock or FakeClock()
    resolver = CredentialResolver(
        provider=EnvironmentSecretProvider(env=env or {"SPN_SECRET": "s3cret"}),
        credential_factory=lambda **kwargs: object(),
    )
    coordinator = ConnectionSyncCoordinator(
        tmp_path,
        ingestion_factory=lambda connection: ingestion or FakeIngestion(),
        clock=the_clock,
    )
    return SubscriptionOnboardingService(
        tmp_path,
        registry=ConnectionRegistry(tmp_path),
        validator=ConnectionValidator(probe=probe or FakeProbe(), clock=the_clock),
        sync_coordinator=coordinator,
        resolver=resolver,
        secret_writer=secret_writer,
        clock=the_clock,
    )


def onboard(service: SubscriptionOnboardingService, **overrides):
    payload = {
        "connection_id": "prod-core",
        "name": "Production Core",
        "tenant_id": TENANT,
        "subscription_id": SUBSCRIPTION,
        "client_id": CLIENT,
        "secret_ref": "env://SPN_SECRET",
    }
    payload.update(overrides)
    return service.add(**payload)


def test_add_registers_connection_without_persisting_secrets(tmp_path: Path) -> None:
    service = build_service(tmp_path)

    detail = onboard(service)

    assert detail["connection_id"] == "prod-core"
    assert detail["subscription_id"] == SUBSCRIPTION
    assert detail["credential"]["secret_ref"] == "env://SPN_SECRET"
    stored = (tmp_path / "state" / "subscription_connections.json").read_text()
    assert "s3cret" not in stored
    assert "env://SPN_SECRET" in stored


def test_add_stores_submitted_client_secret_in_key_vault(tmp_path: Path) -> None:
    writer = FakeSecretWriter()
    service = build_service(tmp_path, secret_writer=writer)

    detail = onboard(service, secret_ref="", client_secret="client-secret-value")

    assert writer.stored == [("prod-core", "client-secret-value")]
    assert (
        detail["credential"]["secret_ref"]
        == "keyvault://kv-aiops-example-test/secrets/aiops-conn-prod-core/v1"
    )
    stored = (tmp_path / "state" / "subscription_connections.json").read_text()
    assert "client-secret-value" not in stored
    assert "keyvault://kv-aiops-example-test/secrets/aiops-conn-prod-core/v1" in stored


def test_add_rejects_secret_ref_and_client_secret_together(tmp_path: Path) -> None:
    service = build_service(tmp_path, secret_writer=FakeSecretWriter())

    with pytest.raises(OnboardingError, match="either secret_ref or client_secret"):
        onboard(service, client_secret="client-secret-value")


def test_add_rejects_duplicate_subscription(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)

    with pytest.raises(DuplicateConnectionError):
        onboard(service, connection_id="prod-core-2")


def test_add_validates_identifiers(tmp_path: Path) -> None:
    service = build_service(tmp_path)

    with pytest.raises(OnboardingError):
        onboard(service, tenant_id="not-a-guid")
    with pytest.raises(OnboardingError):
        onboard(service, connection_id="Bad Id!")


@pytest.mark.parametrize("operation", ["update", "metadata", "disable"])
def test_connection_updates_reject_same_revision_replacement_after_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    service = build_service(tmp_path)
    onboard(service)
    original_save = service.registry.save
    replacement: dict[str, bytes] = {}

    def replace_before_save(connection, **kwargs):
        path = service.registry.store.path
        current = json.loads(path.read_text())
        current["connections"][0]["metadata"]["external_update"] = "preserve"
        path.write_text(json.dumps(current))
        replacement["body"] = path.read_bytes()
        return original_save(connection, **kwargs)

    monkeypatch.setattr(service.registry, "save", replace_before_save)
    with pytest.raises(RegistryConflictError):
        if operation == "update":
            service.update("prod-core", name="Updated")
        elif operation == "metadata":
            service.map_metadata("prod-core", {"business_service": "Payments"})
        else:
            service.disable("prod-core")

    assert service.registry.store.path.read_bytes() == replacement["body"]


def test_operation_state_retries_after_same_revision_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = build_service(tmp_path)
    onboard(service)
    original_save = service.registry.save
    attempts = 0

    def replace_before_first_save(connection, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            path = service.registry.store.path
            current = json.loads(path.read_text())
            current["connections"][0]["metadata"]["external_update"] = "preserve"
            path.write_text(json.dumps(current))
        return original_save(connection, **kwargs)

    monkeypatch.setattr(service.registry, "save", replace_before_first_save)
    result = service._save_operation_state(
        "prod-core", sync_state=SyncState(status="running")
    )

    assert attempts == 2
    assert result.sync_state.status == "running"
    assert service.registry.get("prod-core").metadata["external_update"] == "preserve"


def test_operation_state_retries_a_snapshot_read_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = build_service(tmp_path)
    onboard(service)
    original_get = service.registry.get_with_snapshot
    attempts = 0

    def conflict_on_first_read(connection_id: str):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RegistryConflictError("synthetic read conflict")
        return original_get(connection_id)

    monkeypatch.setattr(service.registry, "get_with_snapshot", conflict_on_first_read)
    result = service._save_operation_state(
        "prod-core", sync_state=SyncState(status="running")
    )

    assert attempts == 2
    assert result.sync_state.status == "running"


def test_add_and_initialize_validates_before_queuing_one_initial_sync(tmp_path: Path) -> None:
    service = build_service(tmp_path)

    result = service.add_and_initialize(
        connection_id="prod-core",
        name="Production Core",
        tenant_id=TENANT,
        subscription_id=SUBSCRIPTION,
        client_id=CLIENT,
        secret_ref="env://SPN_SECRET",
    )

    assert result["validation"]["status"] == "healthy"
    assert result["initial_sync"]["status"] == "running"
    assert result["initial_sync"]["sync_state"]["run_id"]
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if service.detail("prod-core")["sync_status"] == "succeeded":
            break
        time.sleep(0.01)
    assert service.detail("prod-core")["sync_status"] == "succeeded"


def test_add_and_initialize_allows_optional_degradation(tmp_path: Path) -> None:
    service = build_service(tmp_path, probe=FakeProbe(failures={"advisor_read"}))

    result = service.add_and_initialize(
        connection_id="prod-core",
        name="Production Core",
        tenant_id=TENANT,
        subscription_id=SUBSCRIPTION,
        client_id=CLIENT,
        secret_ref="env://SPN_SECRET",
    )

    assert result["validation"]["status"] == "degraded"
    assert result["validation"]["passed"] is True
    assert result["initial_sync"]["status"] == "running"


def test_add_and_initialize_persists_required_failure_without_sync(tmp_path: Path) -> None:
    ingestion = FakeIngestion()
    service = build_service(
        tmp_path,
        probe=FakeProbe(failures={"arg_read"}),
        ingestion=ingestion,
    )

    result = service.add_and_initialize(
        connection_id="prod-core",
        name="Production Core",
        tenant_id=TENANT,
        subscription_id=SUBSCRIPTION,
        client_id=CLIENT,
        secret_ref="env://SPN_SECRET",
    )

    assert result["validation"]["status"] == "failed"
    assert result["initial_sync"]["status"] == "not_started"
    assert result["initial_sync"]["reason"] == "validation_failed"
    assert ingestion.calls == 0
    assert service.detail("prod-core")["health_status"] == "failed"


def test_validate_runs_full_check_suite_and_records_health(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)

    report = service.validate("prod-core")

    assert [check["name"] for check in report["checks"]] == list(CONNECTION_CHECKS)
    assert report["passed"] is True
    assert report["status"] == "healthy"
    assert service.detail("prod-core")["health_status"] == "healthy"


def test_validate_reports_partial_permissions_as_degraded(tmp_path: Path) -> None:
    service = build_service(tmp_path, probe=FakeProbe(failures={"advisor_read"}))
    onboard(service)

    report = service.validate("prod-core")

    assert report["passed"] is True
    assert report["status"] == "degraded"
    assert report["failed_optional"] == ["advisor_read"]
    advisor = next(c for c in report["checks"] if c["name"] == "advisor_read")
    assert advisor["remediation"]


def test_validate_fails_and_skips_when_authentication_fails(tmp_path: Path) -> None:
    service = build_service(tmp_path, probe=FakeProbe(auth_error="invalid client secret"))
    onboard(service)

    report = service.validate("prod-core")

    assert report["passed"] is False
    assert report["status"] == "failed"
    assert report["failed_required"] == [
        "spn_authentication",
        "subscription_reachability",
        "arg_read",
    ]
    skipped = [check["name"] for check in report["checks"] if check["skipped"]]
    assert "advisor_read" in skipped


def test_required_arg_read_failure_blocks_connection(tmp_path: Path) -> None:
    service = build_service(tmp_path, probe=FakeProbe(failures={"arg_read"}))
    onboard(service)

    report = service.validate("prod-core")

    assert report["passed"] is False
    assert "arg_read" in report["failed_required"]


def test_map_metadata_creates_environment_and_business_linkage(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)

    detail = service.map_metadata(
        "prod-core",
        BusinessMetadata(
            business_service="Payments",
            application="checkout-api",
            environment="Production",
            project_owner="alice@example.com",
            support_team="payments-sre",
            criticality="Critical",
            region="eastus",
            cost_center="CC-1001",
        ),
    )

    assert detail["business_metadata"]["business_service"] == "Payments"
    assert detail["business_metadata"]["environment"] == "production"
    assert detail["business_metadata"]["criticality"] == "critical"
    assert detail["missing_metadata"] == []
    assert detail["environment_mappings"][0]["environment_name"] == "production"
    linkage = detail["business_service_linkages"][0]
    assert linkage["business_service_id"] == "Payments"
    assert linkage["application_ids"] == ["checkout-api"]


def test_map_metadata_merges_and_rejects_empty(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)
    service.map_metadata("prod-core", {"business_service": "Payments"})

    detail = service.map_metadata("prod-core", {"region": "westus"})

    assert detail["business_metadata"]["business_service"] == "Payments"
    assert detail["business_metadata"]["region"] == "westus"
    with pytest.raises(OnboardingError):
        service.map_metadata("prod-core", {})

def test_list_exposes_scope_option_metadata_without_credentials(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(
        service,
        metadata=BusinessMetadata(
            business_service="Payments",
            application="checkout-api",
            environment="Production",
            project_owner="alice@example.com",
            support_team="payments-sre",
            criticality="Critical",
            region="eastus",
        ),
    )

    summary = service.list()[0]

    assert summary["business_service"] == "Payments"
    assert summary["application"] == "checkout-api"
    assert summary["environment"] == "production"
    assert summary["owner"] == "alice@example.com"
    assert summary["support_team"] == "payments-sre"
    assert summary["criticality"] == "critical"
    assert summary["region"] == "eastus"
    assert "credential" not in summary


def test_invalid_criticality_is_rejected() -> None:
    with pytest.raises(ValueError):
        BusinessMetadata(criticality="urgent")


def test_sync_records_run_id_and_success_state(tmp_path: Path) -> None:
    ingestion = FakeIngestion()
    service = build_service(tmp_path, ingestion=ingestion)
    onboard(service)

    result = service.sync("prod-core", mode="initial")

    assert result["status"] == "succeeded"
    assert result["run_id"]
    assert result["record_count"] == 7
    assert ingestion.calls == 1
    state = service.detail("prod-core")
    assert state["sync_status"] == "succeeded"
    assert state["last_successful_sync_at"]


def test_failed_sync_preserves_last_successful_sync(tmp_path: Path) -> None:
    clock = FakeClock()
    service = build_service(tmp_path, ingestion=FakeIngestion(), clock=clock)
    onboard(service)
    service.sync("prod-core")
    good = service.detail("prod-core")["last_successful_sync_at"]

    clock.advance(hours=1)
    failing = build_service(
        tmp_path, ingestion=FakeIngestion(error="ARG throttled"), clock=clock
    )
    result = failing.sync("prod-core", mode="scheduled")

    assert result["status"] == "failed"
    assert result["message"] == "ARG throttled"
    assert result["sync_state"]["last_successful_sync_at"] == good
    assert result["sync_state"]["attempts"] == 2
    assert result["health"]["healthy"] is False


def test_disabled_connection_cannot_sync(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)
    service.disable("prod-core")

    with pytest.raises(ValueError):
        service.sync("prod-core")

    assert service.detail("prod-core")["is_active"] is False
    service.enable("prod-core")
    assert service.detail("prod-core")["is_active"] is True


def test_delete_connection_removes_it_from_registry(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)

    deleted = service.delete("prod-core")

    assert deleted["connection_id"] == "prod-core"
    assert service.list() == []
    with pytest.raises(LookupError):
        service.detail("prod-core")


def test_health_reports_stale_data_after_threshold(tmp_path: Path) -> None:
    clock = FakeClock()
    service = build_service(tmp_path, clock=clock)
    onboard(service)
    service.sync("prod-core")

    assert service.health_report("prod-core")["connections"][0]["overall"] == "healthy"

    clock.advance(hours=48)
    report = service.health_report("prod-core")

    summary = report["connections"][0]
    assert summary["overall"] == "stale"
    assert summary["freshness"]["stale"] is True
    assert summary["freshness"]["age_hours"] == 48.0


def test_health_reports_never_synced_connection(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)

    summary = service.health_report()["connections"][0]

    assert summary["overall"] == "unknown"
    assert summary["freshness"]["status"] == "never_synced"


def test_list_filters_disabled_connections(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)
    service.disable("prod-core")

    assert len(service.list()) == 1
    assert service.list(include_disabled=False) == []


def test_sync_uses_connection_scoped_dataset_root(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)

    detail = service.detail("prod-core")

    assert detail["dataset_root"].endswith("connections/prod-core")


def test_arg_connection_probe_uses_connection_client_factory(tmp_path: Path) -> None:
    class ConnectionClient:
        def __init__(self) -> None:
            self.scopes: list[list[str]] = []

        def query(self, _spec, scopes: list[str]) -> list[dict]:
            self.scopes.append(scopes)
            return [{"id": "resource-1"}]

    client = ConnectionClient()
    resolver = CredentialResolver(
        provider=EnvironmentSecretProvider(env={"SPN_SECRET": "s3cret"}),
        credential_factory=lambda **_kwargs: object(),
    )
    service = SubscriptionOnboardingService(
        tmp_path,
        registry=ConnectionRegistry(tmp_path),
        validator=ConnectionValidator(
            probe=ArgConnectionProbe(
                resolver=resolver,
                arg_client_factory=lambda _connection: client,
            )
        ),
        resolver=resolver,
    )
    onboard(service)

    report = service.validate("prod-core", checks=("arg_read",))

    assert report["status"] == "healthy"
    assert client.scopes == [[SUBSCRIPTION]]


def test_update_rotates_credential_reference(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)

    detail = service.update("prod-core", secret_ref="keyvault://kv-aiops-example-prod/secrets/spn")

    assert detail["credential"]["secret_ref"] == "keyvault://kv-aiops-example-prod/secrets/spn"
    assert detail["credential"]["secret_provider"] == "key_vault"


def test_update_stores_rotated_client_secret(tmp_path: Path) -> None:
    writer = FakeSecretWriter()
    service = build_service(tmp_path, secret_writer=writer)
    onboard(service)

    detail = service.update("prod-core", client_secret="rotated-secret")

    assert writer.stored == [("prod-core", "rotated-secret")]
    assert (
        detail["credential"]["secret_ref"]
        == "keyvault://kv-aiops-example-test/secrets/aiops-conn-prod-core/v1"
    )


def test_key_vault_provider_resolves_reference() -> None:
    class Secret:
        value = "from-vault"

    class Client:
        def __init__(self, vault: str) -> None:
            self.vault = vault

        def get_secret(self, name: str, version: str | None = None):
            assert (self.vault, name) == ("kv-aiops-example-prod", "spn")
            return Secret()

    provider = KeyVaultSecretProvider(client_factory=Client)

    assert provider.supports("keyvault://kv-aiops-example-prod/secrets/spn")
    assert provider.resolve("keyvault://kv-aiops-example-prod/secrets/spn") == "from-vault"


def test_default_provider_resolves_key_vault_reference() -> None:
    class Secret:
        value = "from-default-vault"

    class Client:
        def __init__(self, vault: str) -> None:
            self.vault = vault

        def get_secret(self, name: str, version: str | None = None):
            assert (self.vault, name, version) == ("kv-aiops-example-prod", "spn", "v1")
            return Secret()

    provider = default_secret_provider(key_vault_client_factory=Client)

    assert provider.resolve("keyvault://kv-aiops-example-prod/secrets/spn/v1") == "from-default-vault"


def test_key_vault_writer_returns_versioned_reference() -> None:
    class Properties:
        version = "version-1"

    class Secret:
        properties = Properties()

    class Client:
        def __init__(self, vault: str) -> None:
            self.vault = vault

        def set_secret(self, name: str, value: str):
            assert self.vault == "kv-aiops-example-prod"
            assert name == "aiops-conn-prod-core"
            assert value == "from-user"
            return Secret()

    writer = KeyVaultSecretWriter("kv-aiops-example-prod", client_factory=Client)

    assert (
        writer.store(connection_id="prod-core", secret_value="from-user")
        == "keyvault://kv-aiops-example-prod/secrets/aiops-conn-prod-core/version-1"
    )


def test_chained_provider_falls_back_to_environment() -> None:
    provider = ChainedSecretProvider(
        providers=(
            KeyVaultSecretProvider(client_factory=None),
            EnvironmentSecretProvider(env={"VAR": "value"}),
        )
    )

    assert provider.resolve("env://VAR") == "value"
    with pytest.raises(SecretNotFoundError):
        provider.resolve("env://MISSING")


def test_resolver_never_returns_secret_in_description() -> None:
    resolver = CredentialResolver(
        provider=EnvironmentSecretProvider(env={"SPN_SECRET": "s3cret"}),
        credential_factory=lambda **kwargs: kwargs,
    )
    from ontology.subscription_connection import CredentialReference

    reference = CredentialReference(
        credential_id="c1",
        client_id=CLIENT,
        tenant_id=TENANT,
        secret_ref="env://SPN_SECRET",
    )

    described = resolver.describe(reference)

    assert "s3cret" not in str(described)
    assert described["secret_provider"] == "environment"
    assert resolver.build(reference)["client_secret"] == "s3cret"


def test_resolver_builds_managed_identity_without_secret() -> None:
    from ontology.subscription_connection import CredentialReference

    resolver = CredentialResolver(
        provider=EnvironmentSecretProvider(env={}),
        managed_identity_factory=lambda **kwargs: kwargs,
    )
    reference = CredentialReference(
        credential_id="fixture-mi",
        kind="managed_identity",
        client_id=CLIENT,
        tenant_id=TENANT,
    )

    assert resolver.build(reference) == {"client_id": CLIENT}


@pytest.mark.parametrize(
    "factory_name,client_name",
    [
        ("build_connection_arg_client", "AzureResourceGraphClient"),
        ("build_connection_cost_client", "AzureCostManagementClient"),
        ("build_connection_monitor_metrics_client", "AzureMonitorMetricsClient"),
        ("build_connection_logs_client", "AzureMonitorLogsClient"),
        ("build_connection_prometheus_client", "AzureMonitorPrometheusClient"),
    ],
)
def test_connection_clients_use_explicit_managed_identity(
    factory_name, client_name, monkeypatch, tmp_path,
) -> None:
    from onboarding.config import ConnectorConfig
    from ontology.subscription_connection import CredentialReference

    identity = object()
    selected = []

    def managed_identity_factory(**kwargs):
        selected.append(kwargs)
        return identity

    class NoSecrets:
        def resolve(self, _reference):
            pytest.fail("Managed identity must not resolve a secret")

    resolver = CredentialResolver(
        provider=NoSecrets(), managed_identity_factory=managed_identity_factory,
        credential_factory=lambda **_: pytest.fail("MI must not fall back to SP"),
    )
    connection = SubscriptionConnection(
        connection_id="explicit-mi", name="explicit-mi",
        tenant_id=TENANT, subscription_id=SUBSCRIPTION,
        credential=CredentialReference(
            credential_id="explicit-mi", kind="managed_identity",
            client_id=CLIENT, tenant_id=TENANT,
        ),
    )
    monkeypatch.setattr(
        onboarding_runtime, client_name,
        lambda credential, **kwargs: (credential, kwargs),
    )
    credential, _ = getattr(onboarding_runtime, factory_name)(
        ConnectorConfig(output_dir=tmp_path), connection, resolver,
    )
    assert credential is identity
    assert selected == [{"client_id": CLIENT}]


@pytest.mark.parametrize(
    "kind,client_id,active",
    [
        ("managed_identity", None, True),
        ("managed_identity", CLIENT, False),
        ("unsupported", CLIENT, True),
    ],
)
def test_connection_credential_rejects_invalid_identity(kind, client_id, active) -> None:
    from ontology.subscription_connection import CredentialReference

    resolver = CredentialResolver(
        managed_identity_factory=lambda **_: pytest.fail("Invalid identity selected"),
        credential_factory=lambda **_: pytest.fail("Invalid identity fell back"),
    )
    connection = SubscriptionConnection(
        connection_id="invalid-identity", name="invalid-identity",
        tenant_id=TENANT, subscription_id=SUBSCRIPTION,
        credential=CredentialReference(
            credential_id="invalid", kind=kind,
            client_id=client_id, tenant_id=TENANT, active=active,
        ),
    )
    with pytest.raises(SecretNotFoundError):
        onboarding_runtime.build_connection_credential(connection, resolver)


def test_connection_credential_preserves_service_principal_secret_resolution() -> None:
    from ontology.subscription_connection import CredentialReference

    selected = []
    identity = object()

    def service_principal_factory(**kwargs):
        selected.append(kwargs)
        return identity

    resolver = CredentialResolver(
        provider=EnvironmentSecretProvider(env={"SPN_SECRET": "test-only-value"}),
        credential_factory=service_principal_factory,
        managed_identity_factory=lambda **_: pytest.fail("SP must not fall back to MI"),
    )
    connection = SubscriptionConnection(
        connection_id="explicit-sp", name="explicit-sp",
        tenant_id=TENANT, subscription_id=SUBSCRIPTION,
        credential=CredentialReference(
            credential_id="explicit-sp", client_id=CLIENT,
            tenant_id=TENANT, secret_ref="env://SPN_SECRET",
        ),
    )
    assert onboarding_runtime.build_connection_credential(connection, resolver) is identity
    assert selected == [{
        "tenant_id": TENANT, "client_id": CLIENT, "client_secret": "test-only-value",
    }]


def test_inactive_credential_cannot_be_resolved() -> None:
    from ontology.subscription_connection import CredentialReference

    resolver = CredentialResolver(provider=EnvironmentSecretProvider(env={"S": "v"}))
    reference = CredentialReference(
        credential_id="c1",
        client_id=CLIENT,
        tenant_id=TENANT,
        secret_ref="env://S",
        active=False,
    )

    with pytest.raises(SecretNotFoundError):
        resolver.resolve_secret(reference)


def test_redaction_masks_sensitive_keys() -> None:
    payload = {
        "client_id": CLIENT,
        "client_secret": "s3cret",
        "password": "hunter2",
        "secret_ref": "env://SPN_SECRET",
        "nested": [{"api_key": "abc"}],
    }

    redacted = redact_mapping(payload)

    assert redacted["client_id"] == CLIENT
    assert redacted["client_secret"] == "***redacted***"
    assert redacted["password"] == "***redacted***"
    assert redacted["secret_ref"] == "env://SPN_SECRET"
    assert redacted["nested"][0]["api_key"] == "***redacted***"


def test_registry_persists_across_instances(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)

    reloaded = ConnectionRegistry(tmp_path).get("prod-core")

    assert reloaded.subscription_id == SUBSCRIPTION
    assert reloaded.credential.secret_ref == "env://SPN_SECRET"
    assert reloaded.scope_key == f"{TENANT}:{SUBSCRIPTION}:prod-core"


def test_connection_ingestion_still_uses_live_arg_client(tmp_path, monkeypatch) -> None:
    from onboarding.config import ConnectorConfig

    service = build_service(tmp_path)
    onboard(service)
    connection = ConnectionRegistry(tmp_path).get("prod-core")
    built = []

    class FakeArgClient:
        pass

    monkeypatch.setattr(
        "onboarding.runtime.build_connection_arg_client",
        lambda config, candidate, resolver=None: built.append((config, candidate)) or FakeArgClient(),
    )

    ingestion = build_connection_ingestion(
        ConnectorConfig(output_dir=tmp_path, cost_management_enabled=False),
        connection,
        CredentialResolver(
            provider=EnvironmentSecretProvider(env={"SPN_SECRET": "s3cret"}),
            credential_factory=lambda **kwargs: object(),
        ),
    )

    assert ingestion.source.arg.__class__ is FakeArgClient
    assert ingestion.source.mcp is None
    assert ingestion.source.retirement_safe_partitioning is False
    assert ingestion.cost_source is None
    assert built[0][1] is connection


class FakePublisher:
    """Stand-in for the object `publish_factory()` returns -- mirrors the
    real `_InventoryRefreshRunner` adapter's shape (a no-arg `run()`)."""

    def __init__(self, error: str = "") -> None:
        self.error = error
        self.calls = 0

    def run(self, progress_callback=None):
        self.calls += 1
        if self.error:
            raise RuntimeError(self.error)
        if progress_callback is not None:
            progress_callback(
                SimpleNamespace(
                    completed_tables=3,
                    total_tables=12,
                    table_name="silver_resources",
                )
            )
        return {"status": "completed"}


def test_sync_coordinator_reports_progress_through_publish_stages(tmp_path: Path) -> None:
    publisher = FakePublisher()
    coordinator = ConnectionSyncCoordinator(
        tmp_path,
        ingestion_factory=lambda connection: FakeIngestion(),
        publish_factory=lambda connection: publisher,
    )
    service = build_service(tmp_path)
    service.sync_coordinator = coordinator
    onboard(service)
    connection = service.registry.get("prod-core")

    seen: list[tuple[str, int]] = []
    result, state = coordinator.run(
        connection,
        mode="manual",
        progress_callback=lambda stage, message, pct: seen.append((stage, pct)),
    )

    assert result.status == "succeeded"
    assert publisher.calls == 1
    stages = [stage for stage, _ in seen]
    assert stages == [
        "discovering",
        "merging",
        "publishing_ontology",
        "writing_fabric_tables",
        "writing_fabric_tables",
        "succeeded",
    ]
    assert [pct for _, pct in seen] == [10, 45, 65, 85, 89, 100]
    assert state.stage == "succeeded"
    assert state.progress_pct == 100
    assert ("writing_fabric_tables", 89) in seen


def test_sync_coordinator_keeps_fabric_progress_below_terminal_until_publish_finishes(
    tmp_path: Path,
) -> None:
    class ProgressPublisher:
        def run(self, progress_callback=None):
            assert progress_callback is not None
            progress_callback(
                SimpleNamespace(completed_tables=1, total_tables=1, table_name="bronze_resources")
            )
            return {"status": "completed"}

    coordinator = ConnectionSyncCoordinator(
        tmp_path,
        ingestion_factory=lambda connection: FakeIngestion(),
        publish_factory=lambda connection: ProgressPublisher(),
    )
    service = build_service(tmp_path)
    onboard(service)
    connection = service.registry.get("prod-core")
    seen: list[tuple[str, str, int]] = []

    result, state = coordinator.run(
        connection,
        mode="manual",
        progress_callback=lambda stage, message, pct: seen.append((stage, message, pct)),
    )

    assert result.status == "succeeded"
    fabric_updates = [entry for entry in seen if entry[0] == "writing_fabric_tables"]
    assert fabric_updates[-1] == (
        "writing_fabric_tables",
        "Writing Fabric tables: 1/1 tables written (latest: bronze_resources)",
        99,
    )
    assert state.progress_pct == 100


def test_sync_coordinator_surfaces_publish_failure_as_failed_sync(tmp_path: Path) -> None:
    publisher = FakePublisher(error="Fabric write denied")
    coordinator = ConnectionSyncCoordinator(
        tmp_path,
        ingestion_factory=lambda connection: FakeIngestion(),
        publish_factory=lambda connection: publisher,
    )
    service = build_service(tmp_path)
    service.sync_coordinator = coordinator
    onboard(service)
    connection = service.registry.get("prod-core")

    result, state = coordinator.run(connection, mode="manual")

    assert result.status == "failed"
    assert "Fabric write denied" in result.message
    assert state.stage == "failed"
    # Ingestion itself succeeded, so the sync's own record count/version are
    # still captured even though the downstream Fabric publish failed.
    assert result.record_count == 7


def test_sync_coordinator_times_out_a_hung_publish_instead_of_stalling_forever(
    tmp_path: Path,
) -> None:
    """A publish step that never returns must not leave the sync "running"
    forever (the bug this test guards against: the demo "inventory_read_port"
    connection got stuck at stage=writing_fabric_tables indefinitely because
    nothing bounded the Fabric/OneLake publish call). A short
    ``publish_timeout_seconds`` should turn a hang into a normal, retryable
    "failed" sync instead."""

    class HangingPublisher:
        def run(self):
            # Block far longer than the configured timeout; the coordinator
            # must give up waiting rather than hang the calling thread.
            time.sleep(30)
            return {"status": "completed"}

    coordinator = ConnectionSyncCoordinator(
        tmp_path,
        ingestion_factory=lambda connection: FakeIngestion(),
        publish_factory=lambda connection: HangingPublisher(),
        publish_timeout_seconds=1,
    )
    service = build_service(tmp_path)
    service.sync_coordinator = coordinator
    onboard(service)
    connection = service.registry.get("prod-core")

    started = time.monotonic()
    result, state = coordinator.run(connection, mode="manual")
    elapsed = time.monotonic() - started

    assert elapsed < 10, "coordinator.run() should return promptly, not wait for the hang"
    assert result.status == "failed"
    assert "exceeded publish_timeout_seconds" in result.message
    assert state.stage == "failed"


def test_sync_coordinator_rejects_a_non_positive_publish_timeout(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="publish_timeout_seconds must be zero or positive"):
        ConnectionSyncCoordinator(tmp_path, publish_timeout_seconds=-1)


def test_sync_coordinator_progress_callback_exceptions_do_not_break_sync(
    tmp_path: Path,
) -> None:
    coordinator = ConnectionSyncCoordinator(
        tmp_path, ingestion_factory=lambda connection: FakeIngestion()
    )
    service = build_service(tmp_path)
    service.sync_coordinator = coordinator
    onboard(service)
    connection = service.registry.get("prod-core")

    def _bad_callback(stage, message, pct):
        raise RuntimeError("progress sink is down")

    result, _state = coordinator.run(
        connection, mode="manual", progress_callback=_bad_callback
    )

    assert result.status == "succeeded"


def test_sync_async_returns_running_state_immediately(tmp_path: Path) -> None:
    release = threading.Event()

    class BlockingIngestion:
        def run(self):
            release.wait(timeout=5)
            return {"queryVersion": "1.0.0", "datasets": {"entities/resource": {"rowCount": 3}}}

    service = build_service(tmp_path, ingestion=BlockingIngestion())
    onboard(service)

    try:
        result = service.sync_async("prod-core", mode="manual")

        assert result["status"] == "running"
        assert result["sync_state"]["stage"] == "queued"
        assert result["sync_state"]["progress_pct"] == 0
        assert result["run_id"]
    finally:
        release.set()

    for _ in range(50):
        detail = service.detail("prod-core")
        if detail["sync_status"] in {"succeeded", "failed"}:
            break
        time.sleep(0.05)
    assert service.detail("prod-core")["sync_status"] == "succeeded"


@pytest.mark.parametrize("background", [False, True])
def test_api_connection_sync_respects_shared_source_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, background: bool
) -> None:
    from api.runtime import _onboarding_service
    from storage.locking import RunLock

    source_root = tmp_path / "source"
    registry_root = tmp_path / "registry"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(f"storage:\n  output_dir: {source_root}\n", encoding="utf-8")
    monkeypatch.setenv("AIOPS_ARG_CONFIG", str(config_path))
    for name in (
        "AIOPS_CONNECTOR_OUTPUT_DIR",
        "AIOPS_HOME",
        "AIOPS_CONNECTION_KEY_VAULT",
    ):
        monkeypatch.delenv(name, raising=False)
    service = _onboarding_service(output_dir=registry_root)
    service.registry.add(
        SubscriptionConnection(
            connection_id="prod-core",
            name="Production Core",
            tenant_id=TENANT,
            subscription_id=SUBSCRIPTION,
        )
    )
    started = []

    class Ingestion:
        def run(self, *, assert_source_lock_held):
            assert_source_lock_held()
            started.append(True)
            return {"queryVersion": "1.0.0"}

    class InlineExecutor:
        def submit(self, fn, *args):
            fn(*args)

    service.sync_coordinator.ingestion_factory = lambda _connection: Ingestion()
    monkeypatch.setattr(service, "_shared_executor", lambda: InlineExecutor())
    with RunLock(source_root):
        if background:
            service.sync_async("prod-core", mode="manual")
        else:
            with pytest.raises(RuntimeError, match="already running"):
                service.sync("prod-core", mode="manual")

    assert not started
    if background:
        state = service.registry.get("prod-core").sync_state
        assert state.status == "failed"
        assert "already running" in state.message


def test_ingestion_checks_parent_lease_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from onboarding.ingestion_service import IngestionService
    from storage.locking import LeaseLostError

    service = object.__new__(IngestionService)
    service.config = SimpleNamespace(output_dir=tmp_path)
    lost = False
    published = []

    def assert_source_held() -> None:
        if lost:
            raise LeaseLostError("source lease lost")

    def run_locked(*, assert_lock_held):
        nonlocal lost
        assert_lock_held()
        lost = True
        assert_lock_held()
        published.append(True)

    monkeypatch.setattr(service, "_run_locked", run_locked)
    with pytest.raises(LeaseLostError, match="source lease lost"):
        service.run(assert_source_lock_held=assert_source_held)
    assert not published


def test_enqueue_full_sync_restarts_inventory_and_enqueues_ontology(
    tmp_path: Path,
) -> None:
    """The Sync action must resync everything: real inventory ingestion,
    not just the durable ontology refresh -- this is the fix for stale
    connections whose one-and-only initial sync failed with no retry path.
    """
    service = build_service(tmp_path)
    onboard(service)
    connection, revision = service.registry.get_with_revision("prod-core")
    service.registry.save(
        dataclasses.replace(
            connection,
            sync_state=SyncState(status="failed", message="initial sync failed"),
        ),
        expected_revision=revision,
    )
    assert service.detail("prod-core")["sync_status"] == "failed"

    result = service.enqueue_full_sync(
        "prod-core", mode="manual", requested_by="operator@example.com"
    )

    assert "inventory_sync" in result
    assert result["inventory_sync"]["status"] == "running"
    assert result["durable_run"]["status"] in {"queued", "claimed", "running"}

    for _ in range(50):
        legacy = service.registry.get("prod-core").sync_state
        if legacy is not None and legacy.status in {"succeeded", "failed"}:
            break
        time.sleep(0.05)
    legacy = service.registry.get("prod-core").sync_state
    assert legacy.status == "succeeded"
    assert legacy.record_count > 0


def test_enqueue_full_sync_does_not_double_start_a_live_inventory_sync(
    tmp_path: Path,
) -> None:
    release = threading.Event()

    class BlockingIngestion:
        def run(self):
            release.wait(timeout=5)
            return {"queryVersion": "1.0.0", "datasets": {"entities/resource": {"rowCount": 1}}}

    service = build_service(tmp_path, ingestion=BlockingIngestion())
    onboard(service)

    try:
        first = service.sync_async("prod-core", mode="manual")
        result = service.enqueue_full_sync("prod-core", mode="manual")

        assert result["inventory_sync"]["status"] == "already_running"
        assert result["inventory_sync"]["run_id"] == first["run_id"]
        assert "durable_run" in result
    finally:
        release.set()

    for _ in range(50):
        legacy = service.registry.get("prod-core").sync_state
        if legacy is not None and legacy.status in {"succeeded", "failed"}:
            break
        time.sleep(0.05)
    legacy = service.registry.get("prod-core").sync_state
    assert legacy.status == "succeeded"


def test_sync_async_persists_failure_from_background_job(tmp_path: Path) -> None:
    service = build_service(tmp_path, ingestion=FakeIngestion(error="ARG throttled"))
    onboard(service)

    service.sync_async("prod-core", mode="manual")

    for _ in range(50):
        detail = service.detail("prod-core")
        if detail["sync_status"] in {"succeeded", "failed"}:
            break
        time.sleep(0.05)

    detail = service.detail("prod-core")
    assert detail["sync_status"] == "failed"


def test_orphaned_running_sync_is_reconciled_to_failed_on_startup(tmp_path: Path) -> None:
    """A "running" sync_state left by a process that no longer exists (e.g. a
    container restarted mid-sync) must not haunt the connection forever.

    Sync runs on an in-process thread pool with no cross-process durability,
    so a fresh service instance -- standing in for a new container/process --
    can never have a live worker for a "running" state it inherits from disk.
    Construction should reconcile it to "failed" so pollers stop seeing a
    permanently-stuck "running"/"unknown" status.
    """
    service = build_service(tmp_path)
    onboard(service)

    stuck_state = SyncState(
        status="running",
        run_id="orphaned-run-id",
        started_at="2020-01-01T00:00:00Z",
        attempts=1,
        stage="discovery",
        stage_message="Discovering resources",
        message="Discovering resources",
    )
    service._save_operation_state("prod-core", sync_state=stuck_state)
    # Reactive reconciliation (see test below) already catches this on the very
    # next poll from *this* process, since "orphaned-run-id" was never
    # registered as a live run here either -- so this must already read
    # "failed", not "running".
    assert service.detail("prod-core")["sync_status"] == "failed"

    # Simulate a new process/container picking up the same on-disk registry,
    # re-orphaning it first so startup-time reconciliation has something to do.
    stuck_state = SyncState(
        status="running",
        run_id="orphaned-run-id-2",
        started_at="2020-01-01T00:00:00Z",
        attempts=1,
        stage="discovery",
        stage_message="Discovering resources",
        message="Discovering resources",
    )
    service._save_operation_state("prod-core", sync_state=stuck_state)
    restarted_service = build_service(tmp_path)
    detail = restarted_service.detail("prod-core")
    assert detail["sync_status"] == "failed"
    reconciled = restarted_service.registry.get("prod-core").sync_state
    assert reconciled.stage == "failed"
    assert "restart" in reconciled.message.lower()


def test_orphaned_running_sync_is_reconciled_reactively_on_poll(tmp_path: Path) -> None:
    """A "running" sync_state with no live worker on *this* process should be
    reconciled to "failed" the moment it's polled (via ``detail`` or
    ``health_report``), not only at the next process restart.

    This is what lets a stuck sync UI recover within seconds of the owning
    process being killed mid-sync (e.g. by a rolling deploy), instead of
    requiring an operator to notice and manually restart the container.
    """
    service = build_service(tmp_path)
    onboard(service)

    stuck_state = SyncState(
        status="running",
        run_id="orphaned-run-id",
        started_at=(service.clock() - timedelta(minutes=1)).isoformat(),
        attempts=1,
        stage="writing_fabric_tables",
        stage_message="Writing Fabric tables: 51/60 tables written",
        message="Writing Fabric tables: 51/60 tables written",
    )
    service._save_operation_state("prod-core", sync_state=stuck_state)

    detail = service.detail("prod-core")
    assert detail["sync_status"] == "failed"
    reconciled = service.registry.get("prod-core").sync_state
    assert reconciled.stage == "failed"
    assert "restart" in reconciled.message.lower()
    assert reconciled.attempts == 2


def test_reactive_reconciliation_does_not_fail_a_genuinely_live_sync(tmp_path: Path) -> None:
    """The reactive check must never fail a sync that this process is
    actually still executing -- only ones whose run_id it has no record of.
    """
    release = threading.Event()

    class BlockingIngestion:
        def run(self):
            release.wait(timeout=5)
            return {"queryVersion": "1.0.0", "datasets": {"entities/resource": {"rowCount": 3}}}

    service = build_service(tmp_path, ingestion=BlockingIngestion())
    onboard(service)

    try:
        result = service.sync_async("prod-core", mode="manual")
        run_id = result["run_id"]
        # Backdate started_at well past the reactive grace window to prove
        # the liveness check (not the grace window) is what protects it.
        current = service.registry.get("prod-core").sync_state
        import dataclasses as _dc

        backdated = _dc.replace(
            current, started_at=(service.clock() - timedelta(minutes=1)).isoformat()
        )
        service._save_operation_state("prod-core", sync_state=backdated)

        detail = service.detail("prod-core")
        assert detail["sync_status"] == "running"
        assert service.registry.get("prod-core").sync_state.run_id == run_id
    finally:
        release.set()

    for _ in range(50):
        detail = service.detail("prod-core")
        if detail["sync_status"] in {"succeeded", "failed"}:
            break
        time.sleep(0.05)
    assert service.detail("prod-core")["sync_status"] == "succeeded"


def test_queued_sync_is_live_across_replicas_until_worker_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class OtherReplica(SubscriptionOnboardingService):
        _live_run_ids: ClassVar[set[str]] = set()
        _live_run_ids_lock = threading.Lock()

    class QueuedExecutor:
        def __init__(self) -> None:
            self.jobs = []

        def submit(self, fn, *args):
            self.jobs.append((fn, args))

    class GuardedIngestion:
        def run(self, *, assert_source_lock_held):
            assert_source_lock_held()
            return {"queryVersion": "1.0.0"}

    executor = QueuedExecutor()
    service = build_service(tmp_path)
    service.source_lock_root = tmp_path / "source"
    service.sync_coordinator.ingestion_factory = lambda _connection: GuardedIngestion()
    monkeypatch.setattr(service, "_shared_executor", lambda: executor)
    onboard(service)

    try:
        queued = service.sync_async("prod-core", mode="manual")
        connection = service.registry.get("prod-core")
        old_running = dataclasses.replace(
            connection.sync_state,
            started_at=(service.clock() - timedelta(minutes=20)).isoformat(),
        )
        service._save_operation_state("prod-core", sync_state=old_running)
        observer = OtherReplica(
            tmp_path,
            registry=ConnectionRegistry(tmp_path),
            validator=service.validator,
            sync_coordinator=service.sync_coordinator,
            resolver=service.resolver,
            clock=service.clock,
            source_lock_root=service.source_lock_root,
        )

        assert observer.registry.get("prod-core").sync_state.status == "running"
        assert observer.detail("prod-core")["sync_status"] == "running"
        result = observer.enqueue_full_sync("prod-core", mode="manual")
        assert result["inventory_sync"]["status"] == "already_running"
        assert result["inventory_sync"]["run_id"] == queued["run_id"]
    finally:
        for fn, args in executor.jobs:
            fn(*args)

    assert service.registry.get("prod-core").sync_state.status == "succeeded"


@pytest.mark.parametrize("fails", [False, True])
def test_old_sync_worker_cannot_overwrite_a_newer_run(
    tmp_path: Path, fails: bool
) -> None:
    service = build_service(tmp_path)
    onboard(service)
    old_state = SyncState(status="running", run_id="old-run", stage="discovering")
    newer_state = SyncState(status="running", run_id="new-run", stage="queued")
    service._save_operation_state("prod-core", sync_state=old_state)

    class RacingCoordinator:
        def run(self, _connection, **_kwargs):
            service._save_operation_state("prod-core", sync_state=newer_state)
            _kwargs["progress_callback"]("discovering", "old progress", 10)
            assert service.registry.get("prod-core").sync_state == newer_state
            if fails:
                raise RuntimeError("old worker failed")
            return object(), dataclasses.replace(old_state, status="succeeded")

    service.sync_coordinator = RacingCoordinator()
    service._run_sync_job("prod-core", "manual", "old-run")

    assert service.registry.get("prod-core").sync_state == newer_state


def test_sync_worker_does_not_record_failure_after_source_lease_loss(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from storage.locking import LeaseLostError

    service = build_service(tmp_path)
    service.source_lock_root = tmp_path / "source"
    onboard(service)
    running = SyncState(status="running", run_id="run", stage="discovering")
    service._save_operation_state("prod-core", sync_state=running)

    class LostLeaseCoordinator:
        def run(self, _connection, **_kwargs):
            raise LeaseLostError("source lease lost")

    service.sync_coordinator = LostLeaseCoordinator()
    service._run_sync_job("prod-core", "manual", "run")

    assert service.registry.get("prod-core").sync_state == running
    assert "Sync lease lost" in caplog.text


def test_source_takeover_fences_inflight_registry_state(tmp_path: Path) -> None:
    from storage.locking import LeaseLostError

    service = build_service(tmp_path)
    onboard(service)
    running = SyncState(status="running", run_id="run", stage="discovering")
    service._save_operation_state("prod-core", sync_state=running)
    started = threading.Event()
    resume = threading.Event()
    errors = []
    calls = 0

    def old_guard():
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            if not resume.wait(10):
                raise AssertionError("guard was not resumed")
            return
        raise LeaseLostError("source lease lost")

    def old_save():
        try:
            service._save_operation_state(
                "prod-core",
                sync_state=dataclasses.replace(running, stage="succeeded", status="succeeded"),
                expected_run_id="run",
                assert_source_lock_held=old_guard,
            )
        except LeaseLostError as exc:
            errors.append(exc)

    worker = threading.Thread(target=old_save)
    worker.start()
    try:
        assert started.wait(10)
        service.registry.fence_source_run(lambda: None)
    finally:
        resume.set()
        worker.join(timeout=10)

    assert not worker.is_alive()
    assert len(errors) == 1
    assert service.registry.get("prod-core").sync_state == running


def test_late_progress_cannot_restart_a_completed_sync(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)
    running = SyncState(status="running", run_id="run", stage="discovering")
    completed = dataclasses.replace(running, status="succeeded", stage="succeeded")
    service._save_operation_state("prod-core", sync_state=running)
    callbacks = []

    class Coordinator:
        def run(self, _connection, **kwargs):
            callbacks.append(kwargs["progress_callback"])
            return object(), completed

    service.sync_coordinator = Coordinator()
    service._run_sync_job("prod-core", "manual", "run")
    callbacks[0]("writing_fabric_tables", "late progress", 90)

    assert service.registry.get("prod-core").sync_state == completed


def test_orphan_reconciliation_does_not_overwrite_a_newer_run(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)
    old_state = SyncState(
        status="running",
        run_id="old-run",
        started_at=(service.clock() - timedelta(minutes=20)).isoformat(),
    )
    service._save_operation_state("prod-core", sync_state=old_state)
    stale_connection = service.registry.get("prod-core")
    newer_state = SyncState(status="running", run_id="new-run", stage="queued")
    service._save_operation_state("prod-core", sync_state=newer_state)

    observed = service._reconcile_if_orphaned(stale_connection)

    assert observed.sync_state == newer_state
    assert service.registry.get("prod-core").sync_state == newer_state


def test_orphan_reconciliation_waits_for_a_shared_source_writer(tmp_path: Path) -> None:
    from storage.locking import RunLock

    service = build_service(tmp_path)
    service.source_lock_root = tmp_path / "source"
    onboard(service)
    state = SyncState(
        status="running",
        run_id="older-writer",
        started_at=(service.clock() - timedelta(minutes=20)).isoformat(),
    )
    service._save_operation_state("prod-core", sync_state=state)

    with RunLock(service.source_lock_root):
        assert service.detail("prod-core")["sync_status"] == "running"
        assert service.registry.get("prod-core").sync_state == state

    assert service.detail("prod-core")["sync_status"] == "failed"


def test_orphan_reconciliation_retains_status_when_ownership_check_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    service = build_service(tmp_path)
    service.source_lock_root = tmp_path / "source"
    onboard(service)
    state = SyncState(
        status="running",
        run_id="unknown-owner",
        started_at=(service.clock() - timedelta(minutes=20)).isoformat(),
    )
    service._save_operation_state("prod-core", sync_state=state)

    def unavailable(_connection_id):
        raise OSError("ownership storage unavailable")

    monkeypatch.setattr(service, "_sync_ownership_lock", unavailable)
    assert service.detail("prod-core")["sync_status"] == "running"
    assert service.registry.get("prod-core").sync_state == state
    assert "Unable to reconcile orphaned sync" in caplog.text


def test_sync_queue_submission_failure_releases_ownership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailedExecutor:
        def submit(self, *_args):
            raise RuntimeError("executor unavailable")

    service = build_service(tmp_path)
    service.source_lock_root = tmp_path / "source"
    monkeypatch.setattr(service, "_shared_executor", lambda: FailedExecutor())
    onboard(service)

    with pytest.raises(RuntimeError, match="executor unavailable"):
        service.sync_async("prod-core", mode="manual")

    assert service.registry.get("prod-core").sync_state.status == "failed"
    with service._sync_ownership_lock("prod-core"):
        pass


def test_synchronous_sync_cannot_override_a_queued_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class QueuedExecutor:
        def __init__(self) -> None:
            self.job = None

        def submit(self, fn, *args):
            self.job = (fn, args)

    class GuardedIngestion:
        def run(self, *, assert_source_lock_held):
            assert_source_lock_held()
            return {"queryVersion": "1.0.0"}

    executor = QueuedExecutor()
    service = build_service(tmp_path)
    service.source_lock_root = tmp_path / "source"
    service.sync_coordinator.ingestion_factory = lambda _connection: GuardedIngestion()
    monkeypatch.setattr(service, "_shared_executor", lambda: executor)
    onboard(service)
    try:
        queued = service.sync_async("prod-core", mode="manual")
        with pytest.raises(RuntimeError, match="already running"):
            service.sync("prod-core", mode="manual")
        assert service.registry.get("prod-core").sync_state.run_id == queued["run_id"]
    finally:
        if executor.job is not None:
            fn, args = executor.job
            fn(*args)


def test_sync_async_rejects_disabled_connection_immediately(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)
    service.disable("prod-core")

    with pytest.raises((ValueError, OnboardingError)):
        service.sync_async("prod-core")


def test_sync_async_rejects_unknown_mode_immediately(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)

    with pytest.raises(OnboardingError):
        service.sync_async("prod-core", mode="bogus")


def test_api_runtime_has_no_process_local_authoritative_publisher() -> None:
    source = inspect.getsource(onboarding_runtime.build_onboarding_service)

    assert not hasattr(onboarding_runtime, "_InventoryRefreshRunner")
    assert "publish_factory" not in source
    assert "FabricSyncService" not in source


def _finish_durable_publication(
    service: SubscriptionOnboardingService,
    *,
    denied: bool = False,
) -> dict:
    service.ontology_run_store.max_attempts = 1
    accepted = service.enqueue_ontology_refresh(
        "prod-core",
        mode="manual",
        source_generation_id="inventory-generation-7",
        requested_by="operator@example.com",
    )
    run = service.ontology_run_store.get(accepted["run_id"])
    claimed = service.ontology_run_store.claim(
        run["run_id"],
        expected_revision=run["revision"],
        owner="coordinator-job",
        lease_seconds=60,
        now=service.clock(),
    )
    if denied:
        checkpointed = service.ontology_run_store.checkpoint(
            run["run_id"],
            expected_revision=claimed["revision"],
            owner="coordinator-job",
            fencing_token=claimed["fencing_token"],
            name="publication_denied",
            payload={
                "active_generation": "ontology-previous",
                "pointer_etag": "etag-old",
            },
            now=service.clock(),
        )
        return service.ontology_run_store.fail(
            run["run_id"],
            expected_revision=checkpointed["revision"],
            owner="coordinator-job",
            fencing_token=claimed["fencing_token"],
            failure_class="publisher_denied",
            message="publisher identity denied",
            now=service.clock(),
        )
    return service.ontology_run_store.succeed(
        run["run_id"],
        expected_revision=claimed["revision"],
        owner="coordinator-job",
        fencing_token=claimed["fencing_token"],
        checkpoint="publication_succeeded",
        payload={
            "generation_id": "ontology-generation-7",
            "active_generation": "ontology-generation-7",
            "pointer_etag": "etag-new",
            "fabric_run_id": "fabric-run-7",
            "fabric_status": "completed",
        },
        now=service.clock(),
    )


def test_health_reconstructs_durable_publication_after_restart(tmp_path: Path) -> None:
    service = build_service(tmp_path)
    onboard(service)
    terminal = _finish_durable_publication(service)

    restarted = build_service(tmp_path)
    report = restarted.health_report("prod-core")
    summary = report["connections"][0]
    detail = restarted.detail("prod-core")

    assert terminal["status"] == "succeeded"
    assert summary["sync"]["status"] == "succeeded"
    assert summary["sync"]["run_id"] == terminal["run_id"]
    assert summary["sync"]["stage"] == "publication_succeeded"
    assert summary["durable_run"] == {
        "run_id": terminal["run_id"],
        "status": "succeeded",
        "revision": terminal["revision"],
        "source_generation_id": "inventory-generation-7",
        "checkpoint": "publication_succeeded",
        "created_at": terminal["created_at"],
        "updated_at": terminal["updated_at"],
        "failure_class": None,
        "message": None,
        "generation_id": "ontology-generation-7",
        "active_generation": "ontology-generation-7",
        "pointer_etag": "etag-new",
        "fabric_run_id": "fabric-run-7",
        "fabric_status": "completed",
    }
    assert detail["sync_status"] == "succeeded"
    assert detail["durable_run"] == summary["durable_run"]


def test_health_keeps_inventory_status_while_durable_publication_is_queued(
    tmp_path: Path,
) -> None:
    service = build_service(tmp_path)
    onboard(service)
    connection, revision = service.registry.get_with_revision("prod-core")
    service.registry.save(
        dataclasses.replace(
            connection,
            sync_state=SyncState(
                status="failed",
                last_failed_at="2026-01-01T00:00:00Z",
                run_id="inventory-run-7",
                source_version="inventory-generation-7",
                record_count=12605,
                message="inventory failed",
                stage="failed",
                stage_message="inventory failed",
                progress_pct=100,
            ),
            health=ConnectionHealth(
                connection_id="prod-core",
                status="failed",
                last_failure_at="2026-01-01T00:00:00Z",
                details="inventory failed",
                healthy=False,
            ),
        ),
        expected_revision=revision,
    )
    service.ontology_run_store.get_or_create_run(
        connection_id="prod-core",
        source_generation_id="inventory-generation-7",
        trigger="manual",
        requested_by="operator@example.com",
        now=service.clock(),
    )

    summary = service.health_report("prod-core")["connections"][0]

    assert summary["sync"]["status"] == "failed"
    assert summary["sync"]["run_id"] == "inventory-run-7"
    assert summary["sync"]["message"] == "inventory failed"
    assert summary["sync"]["record_count"] == 12605
    assert summary["durable_run"]["status"] == "queued"


def test_health_reconstructs_publisher_denial_without_moving_generation(
    tmp_path: Path,
) -> None:
    service = build_service(tmp_path)
    onboard(service)
    terminal = _finish_durable_publication(service, denied=True)

    restarted = build_service(tmp_path)
    summary = restarted.health_report("prod-core")["connections"][0]

    assert terminal["status"] == "failed"
    assert summary["sync"]["status"] == "failed"
    assert summary["sync"]["stage"] == "publication_denied"
    assert summary["durable_run"]["active_generation"] == "ontology-previous"
    assert summary["durable_run"]["pointer_etag"] == "etag-old"
    assert summary["durable_run"]["generation_id"] is None


def test_health_preserves_legacy_shape_when_no_durable_run_exists(
    tmp_path: Path,
) -> None:
    service = build_service(tmp_path)
    onboard(service)

    summary = service.health_report("prod-core")["connections"][0]

    assert summary["sync"] == SyncState().to_dict()
    assert summary["durable_run"] is None
    assert summary["overall"] == "unknown"


def test_sync_route_and_service_cannot_resolve_authoritative_storage_methods() -> None:
    route_source = inspect.getsource(sync_connection)
    service_source = inspect.getsource(SubscriptionOnboardingService)

    for forbidden in (
        "stage_generation",
        "conditional_promote",
        "active_pointer",
        "OneLakeWriter",
        "FabricSyncService",
    ):
        assert forbidden not in route_source
        assert forbidden not in service_source
    assert "ThreadPoolExecutor" not in inspect.getsource(
        SubscriptionOnboardingService.enqueue_ontology_refresh
    )
