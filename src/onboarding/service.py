"""Subscription onboarding service.

The single entry point for create, update, delete, disable, enable, list,
detail, validate, sync, health, and metadata mapping. Deliberately
transport-agnostic so a future API layer reuses it without duplicating
business logic.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
import re
import tempfile
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

from ontology.subscription_connection import (
    BusinessServiceLinkage,
    CredentialReference,
    EnvironmentMapping,
    SubscriptionConnection,
    SyncState,
)
from ontology_discovery.command_intake import (
    CommandIntakeService,
    scope_receipt,
)
from ontology_discovery.store import OntologyRunStore
from storage.fs import is_onelake_uri, resolve_root
from storage.locking import (
    LeaseLostError,
    RunLock,
    RunLockContended,
    connection_sync_lock,
)
from storage.renewing_run import RenewableLeaseGuard, renewing_run_lock

from .credentials import (
    CredentialResolver,
    EnvironmentSecretProvider,
    SecretStorageError,
    SecretWriter,
    redact_mapping,
)
from .health import HealthEvaluator
from .log_redaction import log_ref
from .metadata import BusinessMetadata
from .registry import (
    ConnectionRegistry,
    DuplicateConnectionError,
    RegistryConflictError,
)
from .sync import ConnectionSyncCoordinator, SyncResult
from .validation import ConnectionValidator, ValidationReport

logger = logging.getLogger(__name__)

_CONNECTION_ID = re.compile(r"^[a-z0-9][a-z0-9-_]{1,62}$")
_GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


class OnboardingError(RuntimeError):
    """Raised when an onboarding operation cannot be completed."""


ORPHAN_SYNC_GRACE_MINUTES = 15
ORPHAN_SYNC_REACTIVE_GRACE_SECONDS = 5
_UNSET = object()


class SubscriptionOnboardingService:
    #: Shared across every instance rather than per-service so that repeated
    #: `SubscriptionOnboardingService(...)` construction (e.g. one call per
    #: API request in tests, or hot-reload in dev) doesn't leak a thread pool
    #: per instance. Sync jobs are I/O-bound (Azure ARG calls, Fabric writes),
    #: so a small bounded pool is enough to keep a handful of connections
    #: syncing concurrently without unbounded thread growth.
    _executor: ThreadPoolExecutor | None = None

    #: Process-local fast path; configured source roots also use a
    #: cross-replica lease from enqueue until the worker finishes.
    _live_run_ids: ClassVar[set[str]] = set()
    _live_run_ids_lock = threading.Lock()

    def __init__(
        self,
        output_dir: str,
        registry: ConnectionRegistry | None = None,
        validator: ConnectionValidator | None = None,
        sync_coordinator: ConnectionSyncCoordinator | None = None,
        resolver: CredentialResolver | None = None,
        secret_writer: SecretWriter | None = None,
        health_evaluator: HealthEvaluator | None = None,
        ontology_run_store: OntologyRunStore | None = None,
        ontology_command_intake: CommandIntakeService | None = None,
        clock: Callable[[], datetime] | None = None,
        preflight_validator_factory: Callable[[CredentialResolver], ConnectionValidator] | None = None,
        source_lock_root: str | Path | None = None,
        reconcile_orphaned_syncs: bool = True,
    ) -> None:
        self.output_dir = resolve_root(str(output_dir))
        self.source_lock_root = (
            resolve_root(str(source_lock_root)) if source_lock_root is not None else None
        )
        self.registry = registry or ConnectionRegistry(self.output_dir)
        self.validator = validator or ConnectionValidator(clock=clock)
        self.sync_coordinator = sync_coordinator or ConnectionSyncCoordinator(
            self.output_dir, clock=clock
        )
        self.resolver = resolver or CredentialResolver()
        self.secret_writer = secret_writer
        self.health = health_evaluator or HealthEvaluator(clock=clock)
        self.ontology_run_store = ontology_run_store or OntologyRunStore(
            self._default_ontology_run_store_path(self.output_dir)
        )
        self.ontology_command_intake = ontology_command_intake
        self.clock = clock or (lambda: datetime.now(UTC))
        self.preflight_validator_factory = preflight_validator_factory
        if reconcile_orphaned_syncs:
            self._reconcile_orphaned_syncs()

    @staticmethod
    def _default_ontology_run_store_path(output_dir: Path | str) -> Path:
        """Resolve the on-disk path for the default `OntologyRunStore`.

        `OntologyRunStore` is a local JSON-file store with no OneLake backend
        (unlike the registry/publication-state stores, it has no document-store
        variant). When `output_dir` is a local path this mirrors it directly
        under `state/`. When `output_dir` is a OneLake URI, `output_dir / ...`
        would raise (a `str` has no `/` operator), so this keeps the run
        ledger on local container disk instead -- acceptable because it is
        in-flight run bookkeeping that is not expected to survive a
        container restart either way.
        """
        if is_onelake_uri(output_dir):
            local_dir = Path(tempfile.gettempdir()) / "aiops-onboarding-state"
            local_dir.mkdir(parents=True, exist_ok=True)
            return local_dir / "ontology_discovery_runs.json"
        return Path(output_dir) / "state" / "ontology_discovery_runs.json"

    def _reconcile_orphaned_syncs(self) -> None:
        """Reconcile old syncs only when no cooperating worker owns them."""
        try:
            connections = self.registry.list()
        except Exception:
            logger.warning("Unable to load registry for orphaned-sync reconciliation", exc_info=True)
            return
        for connection in connections:
            self._reconcile_if_orphaned(
                connection, grace_seconds=ORPHAN_SYNC_GRACE_MINUTES * 60
            )

    def _sync_ownership_lock(self, connection_id: str) -> RunLock:
        if self.source_lock_root is None:
            raise RuntimeError("A source root is required for sync ownership")
        return connection_sync_lock(self.source_lock_root, connection_id)

    def _reconcile_if_orphaned(
        self,
        connection: SubscriptionConnection,
        *,
        grace_seconds: int = ORPHAN_SYNC_REACTIVE_GRACE_SECONDS,
    ) -> SubscriptionConnection:
        """Fail an unchanged orphan only when its shared ownership is available."""
        state = connection.sync_state
        if state is None or state.status != "running":
            return connection
        with self._live_run_ids_lock:
            is_live = state.run_id in self._live_run_ids
        if is_live:
            return connection
        if state.started_at:
            try:
                started_at = datetime.fromisoformat(state.started_at)
            except ValueError:
                started_at = None
            if started_at is not None and self.clock() - started_at < timedelta(
                seconds=grace_seconds
            ):
                return connection
        try:
            with ExitStack() as locks:
                if self.source_lock_root is not None:
                    owner = locks.enter_context(
                        renewing_run_lock(self._sync_ownership_lock(connection.connection_id))
                    )
                    source = locks.enter_context(
                        renewing_run_lock(RunLock(self.source_lock_root))
                    )
                    owner.assert_held()
                    source.assert_held()
                failed_state = dataclasses.replace(
                    state,
                    status="failed",
                    last_failed_at=_iso(self.clock()),
                    attempts=state.attempts + 1,
                    stage="failed",
                    stage_message="Sync interrupted by a service restart or deployment",
                    message="Sync interrupted by a service restart or deployment",
                )
                saved = self._save_operation_state(
                    connection.connection_id,
                    sync_state=failed_state,
                    expected_sync_state=state,
                )
                logger.warning(
                    "Reconciled orphaned sync for connection %s (run_id=%s)",
                    log_ref(connection.connection_id),
                    state.run_id,
                )
                return saved
        except RunLockContended:
            return connection
        except RegistryConflictError:
            return self.registry.get(connection.connection_id)
        except Exception:
            logger.warning(
                "Unable to reconcile orphaned sync for %s",
                log_ref(connection.connection_id),
                exc_info=True,
            )
            return connection

    @classmethod
    def _shared_executor(cls) -> ThreadPoolExecutor:
        if cls._executor is None:
            cls._executor = ThreadPoolExecutor(
                max_workers=4, thread_name_prefix="onboarding-sync"
            )
        return cls._executor

    def _credential_secret_ref(
        self,
        *,
        connection_id: str,
        secret_ref: str | None = None,
        client_secret: str | None = None,
    ) -> str | None:
        if str(secret_ref or "").strip() and str(client_secret or ""):
            raise OnboardingError("Provide either secret_ref or client_secret, not both")
        if not str(client_secret or ""):
            return secret_ref
        if self.secret_writer is None:
            raise SecretStorageError(
                "No Key Vault writer is configured for storing submitted client secrets"
            )
        return self.secret_writer.store(
            connection_id=connection_id, secret_value=str(client_secret)
        )

    def preflight(
        self, *, connection_id: str, tenant_id: str, subscription_id: str,
        client_id: str, client_secret: str,
    ) -> dict[str, Any]:
        """Probe proposed SPN access without persisting a credential or connection."""
        identifier = _validate_connection_id(connection_id)
        tenant_id = _validate_guid(tenant_id, "tenant_id")
        subscription_id = _validate_guid(subscription_id, "subscription_id")
        client_id = _validate_guid(client_id, "client_id")
        if not client_secret or len(client_secret) > 16_384:
            raise OnboardingError("A client secret of 1–16384 characters is required for preflight")
        if self.preflight_validator_factory is None:
            raise OnboardingError("Read-only connection preflight is not configured")
        resolver = CredentialResolver(
            provider=EnvironmentSecretProvider(env={"AIOPS_PREFLIGHT_SECRET": client_secret}),
            credential_factory=self.resolver.credential_factory,
        )
        connection = SubscriptionConnection(
            connection_id=identifier, name=identifier, tenant_id=tenant_id,
            subscription_id=subscription_id,
            credential=CredentialReference(
                credential_id=f"{identifier}-preflight", kind="service_principal",
                client_id=client_id, tenant_id=tenant_id,
                secret_ref="env://AIOPS_PREFLIGHT_SECRET", scope=f"/subscriptions/{subscription_id}",
            ),
        )
        report = self.preflight_validator_factory(resolver).validate(connection).to_dict()
        for check in report["checks"]:
            if not check["passed"]:
                check["detail"] = "Access probe failed; review the named check and its remediation."
        return {**report, "advisory_only": True, "persisted": False, "sync_started": False}

    def add(
        self,
        *,
        connection_id: str,
        name: str | None = None,
        tenant_id: str,
        subscription_id: str,
        client_id: str,
        secret_ref: str | None = None,
        client_secret: str | None = None,
        credential_id: str | None = None,
        metadata: BusinessMetadata | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        identifier = _validate_connection_id(connection_id)
        _validate_guid(tenant_id, "tenant_id")
        _validate_guid(subscription_id, "subscription_id")
        _validate_guid(client_id, "client_id")
        _ensure_addable(self.registry, identifier, tenant_id, subscription_id)
        stored_secret_ref = self._credential_secret_ref(
            connection_id=identifier,
            secret_ref=secret_ref,
            client_secret=client_secret,
        )
        if not str(stored_secret_ref or "").strip():
            raise OnboardingError(
                "secret_ref is required; submit a client_secret only when "
                "Key Vault storage is configured"
            )

        business = BusinessMetadata.from_mapping(metadata)
        credential = CredentialReference(
            credential_id=credential_id or f"{identifier}-spn",
            kind="service_principal",
            client_id=client_id,
            tenant_id=tenant_id,
            secret_ref=str(stored_secret_ref).strip(),
            scope=f"/subscriptions/{subscription_id}",
        )
        connection = SubscriptionConnection(
            connection_id=identifier,
            name=str(name or identifier).strip(),
            tenant_id=tenant_id,
            subscription_id=subscription_id,
            credential=credential,
            sync_state=SyncState(status="pending"),
            environment_mappings=_environment_mappings(
                identifier, tenant_id, subscription_id, business
            ),
            business_service_linkages=_business_linkages(identifier, business),
            is_active=True,
            metadata={
                "business": business.to_dict(),
                "created_at": _iso(self.clock()),
                "updated_at": _iso(self.clock()),
            },
        )
        self.registry.add(connection)
        return self.detail(identifier)

    def add_and_initialize(
        self,
        *,
        connection_id: str,
        name: str | None = None,
        tenant_id: str,
        subscription_id: str,
        client_id: str,
        secret_ref: str | None = None,
        client_secret: str | None = None,
        credential_id: str | None = None,
        metadata: BusinessMetadata | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a connection, validate it, and queue its first sync when safe."""
        detail = self.add(
            connection_id=connection_id,
            name=name,
            tenant_id=tenant_id,
            subscription_id=subscription_id,
            client_id=client_id,
            secret_ref=secret_ref,
            client_secret=client_secret,
            credential_id=credential_id,
            metadata=metadata,
        )
        identifier = detail["connection_id"]
        validation = self.validate(identifier)
        initial_sync: dict[str, Any] = {
            "connection_id": identifier,
            "status": "not_started",
            "reason": "validation_failed",
            "sync_state": self.registry.get(identifier).sync_state.to_dict(),
        }
        if validation["passed"]:
            initial_sync = self.sync_async(identifier, mode="initial")
        return {
            **self.detail(identifier),
            "validation": validation,
            "initial_sync": initial_sync,
        }

    def update(
        self,
        connection_id: str,
        *,
        name: str | None = None,
        client_id: str | None = None,
        secret_ref: str | None = None,
        client_secret: str | None = None,
        credential_id: str | None = None,
    ) -> dict[str, Any]:
        connection, revision, snapshot = self.registry.get_with_snapshot(connection_id)
        credential = connection.credential
        if client_id is not None:
            _validate_guid(client_id, "client_id")
        stored_secret_ref = self._credential_secret_ref(
            connection_id=connection.connection_id,
            secret_ref=secret_ref,
            client_secret=client_secret,
        )
        if any(value is not None for value in (client_id, stored_secret_ref, credential_id)):
            base = credential or CredentialReference(
                credential_id=f"{connection.connection_id}-spn",
                tenant_id=connection.tenant_id,
            )
            credential = CredentialReference(
                credential_id=credential_id or base.credential_id,
                kind=base.kind,
                client_id=client_id or base.client_id,
                tenant_id=connection.tenant_id,
                secret_ref=(
                    stored_secret_ref.strip() if stored_secret_ref else base.secret_ref
                ),
                scope=base.scope or f"/subscriptions/{connection.subscription_id}",
                scopes=base.scopes,
                expires_at=base.expires_at,
                active=base.active,
            )
        updated = _replace(
            connection,
            name=str(name).strip() if name else connection.name,
            credential=credential,
            metadata={**connection.metadata, "updated_at": _iso(self.clock())},
        )
        self.registry.save(updated, expected_revision=revision, expected_snapshot=snapshot)
        return self.detail(connection.connection_id)

    def map_metadata(
        self,
        connection_id: str,
        metadata: BusinessMetadata | dict[str, Any],
    ) -> dict[str, Any]:
        connection, revision, snapshot = self.registry.get_with_snapshot(connection_id)
        incoming = BusinessMetadata.from_mapping(metadata)
        if incoming.is_empty:
            raise OnboardingError("At least one business metadata field must be provided")
        merged = self.registry.metadata_for(connection).merge(incoming)
        updated = _replace(
            connection,
            environment_mappings=_environment_mappings(
                connection.connection_id, connection.tenant_id, connection.subscription_id, merged
            ),
            business_service_linkages=_business_linkages(connection.connection_id, merged),
            metadata={
                **connection.metadata,
                "business": merged.to_dict(),
                "updated_at": _iso(self.clock()),
            },
        )
        self.registry.save(updated, expected_revision=revision, expected_snapshot=snapshot)
        return self.detail(connection.connection_id)

    def disable(self, connection_id: str) -> dict[str, Any]:
        return self._set_active(connection_id, False)

    def enable(self, connection_id: str) -> dict[str, Any]:
        return self._set_active(connection_id, True)

    def delete(self, connection_id: str) -> dict[str, Any]:
        connection = self.registry.delete(connection_id)
        return self._summary(connection)

    def list(self, *, include_disabled: bool = True) -> list[dict[str, Any]]:
        return [
            self._summary(connection)
            for connection in self.registry.list(include_disabled=include_disabled)
        ]

    def detail(self, connection_id: str) -> dict[str, Any]:
        connection = self.registry.get(connection_id)
        connection = self._reconcile_if_orphaned(connection)
        durable_run = self._durable_run_projection(connection.connection_id)
        projected_sync = self._project_durable_sync(
            connection.sync_state or SyncState(),
            durable_run,
        )
        if projected_sync is not connection.sync_state:
            connection = _replace(connection, sync_state=projected_sync)
        business = self.registry.metadata_for(connection)
        freshness = self.sync_coordinator.freshness(connection.sync_state)
        return {
            **self._summary(connection),
            "sync_status": (connection.sync_state or SyncState()).status,
            "credential": self.resolver.describe(connection.credential),
            "business_metadata": business.to_dict(),
            "missing_metadata": business.missing_fields(),
            "environment_mappings": [item.to_dict() for item in connection.environment_mappings],
            "business_service_linkages": [
                item.to_dict() for item in connection.business_service_linkages
            ],
            "freshness": freshness,
            "dataset_root": str(self.sync_coordinator.connection_output_dir(connection)),
            "durable_run": durable_run,
        }

    def validate(
        self, connection_id: str, *, checks: tuple[str, ...] | None = None
    ) -> dict[str, Any]:
        connection = self.registry.get(connection_id)
        report: ValidationReport = self.validator.validate(connection, checks=checks)
        if checks is None:
            health = self.health.from_validation(connection, report)
            health = self._save_operation_state(
                connection_id, health=health
            ).health
        else:
            health = self.registry.get(connection_id).health or self.health.from_validation(
                connection, report
            )
        return {**report.to_dict(), "health": health.to_dict()}

    def sync(
        self,
        connection_id: str,
        *,
        mode: str = "initial",
        run_id: str | None = None,
        assert_source_lock_held: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Sync one connection, optionally under a caller-owned source lease."""
        if assert_source_lock_held is None and self.source_lock_root is not None:
            with renewing_run_lock(RunLock(self.source_lock_root)) as lock:
                if is_onelake_uri(self.registry.root):
                    self.registry.fence_source_run(lock.assert_held)
                return self.sync(
                    connection_id,
                    mode=mode,
                    run_id=run_id,
                    assert_source_lock_held=lock.assert_held,
                )
        if self.source_lock_root is not None:
            with renewing_run_lock(self._sync_ownership_lock(connection_id)) as owner:
                def assert_both_held() -> None:
                    if assert_source_lock_held is not None:
                        assert_source_lock_held()
                    owner.assert_held()

                return self._sync_owned(
                    connection_id,
                    mode=mode,
                    run_id=run_id,
                    assert_source_lock_held=assert_both_held,
                )
        return self._sync_owned(
            connection_id,
            mode=mode,
            run_id=run_id,
            assert_source_lock_held=assert_source_lock_held,
        )

    def _sync_owned(
        self,
        connection_id: str,
        *,
        mode: str,
        run_id: str | None,
        assert_source_lock_held: Callable[[], None] | None,
    ) -> dict[str, Any]:
        if assert_source_lock_held is not None:
            assert_source_lock_held()
        connection = self.registry.get(connection_id)
        if (
            self.source_lock_root is not None
            and connection.sync_state is not None
            and connection.sync_state.status == "running"
            and connection.sync_state.run_id != run_id
        ):
            raise RegistryConflictError(
                f"Connection '{connection_id}' already has a running sync"
            )
        result: SyncResult
        state: SyncState
        result, state = self.sync_coordinator.run(
            connection,
            mode=mode,
            run_id=run_id,
            **(
                {"assert_source_lock_held": assert_source_lock_held}
                if assert_source_lock_held is not None
                else {}
            ),
        )
        if assert_source_lock_held is not None:
            assert_source_lock_held()
        health = self.health.from_sync(connection, state)
        if assert_source_lock_held is not None:
            assert_source_lock_held()
        saved = self._save_operation_state(
            connection_id,
            sync_state=state,
            health=health,
            expected_sync_state=connection.sync_state,
            assert_source_lock_held=assert_source_lock_held,
        )
        if assert_source_lock_held is not None:
            assert_source_lock_held()
        state = saved.sync_state
        health = saved.health
        return {**result.to_dict(), "sync_state": state.to_dict(), "health": health.to_dict()}

    def sync_async(
        self, connection_id: str, *, mode: str = "initial", run_id: str | None = None
    ) -> dict[str, Any]:
        """Kick off a connection sync on a background thread and return
        immediately with a "running" ``sync_state`` for the caller to poll
        (via :meth:`health_report`).

        A synchronous ``requests.post(".../sync")`` from a UI can time out
        well before discovery + merge + Fabric publish finishes for a large
        subscription; this lets the API respond in milliseconds while the
        real work continues, with live stage/progress persisted onto the
        connection's ``sync_state`` after every stage transition so a poller
        sees incremental updates rather than only a final result.

        Raises the same validation errors as :meth:`sync` synchronously
        (unknown connection, disabled connection, bad mode) so callers get an
        immediate 4xx instead of a background failure for cases that are
        really request errors, not sync failures.
        """
        connection = self._reconcile_if_orphaned(self.registry.get(connection_id))
        if mode not in {"initial", "scheduled", "manual"}:
            raise OnboardingError("sync mode must be initial, scheduled, or manual")
        if not connection.is_active:
            raise OnboardingError(
                f"Connection '{connection_id}' is disabled; enable it before syncing"
            )

        ownership = ExitStack()
        owner = None
        try:
            if self.source_lock_root is not None:
                owner = ownership.enter_context(
                    renewing_run_lock(self._sync_ownership_lock(connection.connection_id))
                )
        except RunLockContended as exc:
            current = self.registry.get(connection_id)
            state = current.sync_state
            if state is not None and state.status == "running":
                return {
                    "connection_id": connection_id,
                    "run_id": state.run_id,
                    "status": "already_running",
                    "sync_state": state.to_dict(),
                }
            raise RegistryConflictError(
                f"Connection '{connection_id}' is starting a sync; retry shortly"
            ) from exc

        identifier = run_id or str(uuid.uuid4())
        saved = None
        try:
            if owner is not None and is_onelake_uri(self.registry.root):
                self.registry.fence_source_run(owner.assert_held)
            connection = self.registry.get(connection_id)
            if not connection.is_active:
                raise OnboardingError(
                    f"Connection '{connection_id}' is disabled; enable it before syncing"
                )
            previous = connection.sync_state or SyncState()
            with self._live_run_ids_lock:
                locally_running = previous.run_id in self._live_run_ids
            if previous.status == "running" and (
                self.source_lock_root is not None or locally_running
            ):
                ownership.close()
                return {
                    "connection_id": connection_id,
                    "run_id": previous.run_id,
                    "status": "already_running",
                    "sync_state": previous.to_dict(),
                }
            running_state = SyncState(
                status="running",
                last_synced_at=previous.last_synced_at,
                last_successful_sync_at=previous.last_successful_sync_at,
                last_failed_at=previous.last_failed_at,
                run_id=identifier,
                started_at=_iso(self.clock()),
                source_version=previous.source_version,
                record_count=previous.record_count,
                attempts=previous.attempts,
                message=f"{mode} sync queued",
                stage="queued",
                stage_message=f"{mode} sync queued",
                progress_pct=0,
            )
            if owner is not None:
                owner.assert_held()
            saved = self._save_operation_state(
                connection_id,
                sync_state=running_state,
                expected_sync_state=connection.sync_state,
                assert_source_lock_held=owner.assert_held if owner is not None else None,
            )
            with self._live_run_ids_lock:
                self._live_run_ids.add(identifier)
            self._shared_executor().submit(
                self._run_sync_job, connection_id, mode, identifier, ownership, owner
            )
        except BaseException:
            with self._live_run_ids_lock:
                self._live_run_ids.discard(identifier)
            if saved is not None:
                try:
                    failed = dataclasses.replace(
                        saved.sync_state,
                        status="failed",
                        last_failed_at=_iso(self.clock()),
                        attempts=saved.sync_state.attempts + 1,
                        stage="failed",
                        stage_message="Unable to queue sync",
                        message="Unable to queue sync",
                    )
                    self._save_operation_state(
                        connection_id,
                        sync_state=failed,
                        expected_run_id=identifier,
                        assert_source_lock_held=owner.assert_held if owner is not None else None,
                    )
                except Exception:
                    logger.exception("Unable to persist queue failure for %s", log_ref(connection_id))
            ownership.close()
            raise
        return {
            "connection_id": connection_id,
            "run_id": identifier,
            "status": "running",
            "sync_state": saved.sync_state.to_dict(),
        }

    def enqueue_ontology_refresh(
        self,
        connection_id: str,
        *,
        mode: str = "manual",
        source_generation_id: str | None = None,
        requested_by: str = "system",
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        """Record a durable ontology refresh without starting local work.

        This is the compatibility seam used by the existing Sync route.
        Inventory ingestion callers may continue to use :meth:`sync` or
        :meth:`sync_async`; ontology refresh itself is never submitted to the
        process-local executor.
        """
        connection = self.registry.get(connection_id)
        if mode not in {"initial", "scheduled", "manual"}:
            raise OnboardingError("sync mode must be initial, scheduled, or manual")
        if not connection.is_active:
            raise OnboardingError(
                f"Connection '{connection_id}' is disabled; enable it before syncing"
            )
        previous = connection.sync_state or SyncState()
        generation = str(
            source_generation_id
            or previous.run_id
            or previous.source_version
            or "pending"
        ).strip()
        if self.ontology_command_intake is not None and mode == "manual":
            moment = self.clock()
            command = self.ontology_command_intake.enqueue_manual_run(
                actor_hash=hashlib.sha256(requested_by.encode()).hexdigest(),
                effective_scope_hash=scope_receipt(
                    connection, "ontology.discovery.run"
                ),
                connection_id=connection_id,
                action="ontology.discovery.run",
                issued_at=moment,
                expires_at=moment + timedelta(minutes=15),
                idempotency_key=(
                    idempotency_key
                    or hashlib.sha256(
                        f"{connection_id}|{generation}|{mode}".encode()
                    ).hexdigest()
                ),
                reason="Manual Sync requested",
            )
            compatibility_state = SyncState(
                status="running",
                last_synced_at=previous.last_synced_at,
                last_successful_sync_at=previous.last_successful_sync_at,
                last_failed_at=previous.last_failed_at,
                run_id=command["command_id"],
                started_at=command["created_at"],
                source_version=previous.source_version,
                record_count=previous.record_count,
                attempts=previous.attempts,
                message="manual sync queued",
                stage="queued",
                stage_message="manual sync queued",
                progress_pct=0,
            )
            return {
                "connection_id": connection_id,
                "run_id": command["command_id"],
                "status": "running",
                "mode": mode,
                "sync_state": compatibility_state.to_dict(),
                "durable_command": {
                    key: command.get(key)
                    for key in (
                        "command_id",
                        "type",
                        "status",
                        "revision",
                        "created_at",
                        "updated_at",
                    )
                },
            }
        run, created = self.ontology_run_store.get_or_create_run(
            connection_id=connection_id,
            source_generation_id=generation,
            trigger=mode,
            requested_by=requested_by,
            now=self.clock(),
        )
        compatibility_state = SyncState(
            status="running",
            last_synced_at=previous.last_synced_at,
            last_successful_sync_at=previous.last_successful_sync_at,
            last_failed_at=previous.last_failed_at,
            run_id=run["run_id"],
            started_at=run["created_at"],
            source_version=previous.source_version,
            record_count=previous.record_count,
            attempts=previous.attempts,
            message=f"{mode} sync queued",
            stage="queued",
            stage_message=f"{mode} sync queued",
            progress_pct=0,
        )
        return {
            "connection_id": connection_id,
            "run_id": run["run_id"],
            "status": "running",
            "mode": mode,
            "sync_state": compatibility_state.to_dict(),
            "durable_run": {
                "run_id": run["run_id"],
                "status": run["status"],
                "revision": run["revision"],
                "source_generation_id": run["source_generation_id"],
                "checkpoint": run["checkpoint"]["name"],
                "generation_id": run["checkpoint"]["payload"].get(
                    "generation_id"
                ),
                "active_generation": run["checkpoint"]["payload"].get(
                    "active_generation"
                ),
                "pointer_etag": run["checkpoint"]["payload"].get("pointer_etag"),
                "created": created,
            },
        }

    def enqueue_full_sync(
        self,
        connection_id: str,
        *,
        mode: str = "manual",
        requested_by: str = "system",
    ) -> dict[str, Any]:
        """Resync everything: real inventory ingestion plus the durable
        ontology refresh.

        The Sync action in the UI is expected to resync everything, but
        ``/sync`` historically called only :meth:`enqueue_ontology_refresh`,
        which left stale/failed inventory data with no retry path -- real
        ingestion (:meth:`sync_async`) was only ever triggered once, at
        connection creation. This restarts inventory ingestion too (unless
        one is already live on this process) and always enqueues the
        ontology refresh alongside it.
        """
        connection = self.registry.get(connection_id)
        connection = self._reconcile_if_orphaned(connection)
        state = connection.sync_state
        with self._live_run_ids_lock:
            locally_running = state is not None and state.run_id in self._live_run_ids
        inventory_already_running = bool(
            state is not None
            and state.status == "running"
            and (locally_running or self.source_lock_root is not None)
        )
        result = self.enqueue_ontology_refresh(
            connection_id, mode=mode, requested_by=requested_by
        )
        if inventory_already_running:
            inventory_result: dict[str, Any] = {
                "status": "already_running",
                "run_id": state.run_id,
                "sync_state": state.to_dict(),
            }
        else:
            inventory_result = self.sync_async(connection_id, mode=mode)
            result = {**result, "sync_state": inventory_result["sync_state"]}
        return {**result, "inventory_sync": inventory_result}

    def _run_sync_job(
        self,
        connection_id: str,
        mode: str,
        run_id: str,
        ownership: ExitStack | None = None,
        owner: RunLock | RenewableLeaseGuard | None = None,
    ) -> None:
        """Background-thread worker for :meth:`sync_async`.

        Runs on the shared executor, so this must not raise: any failure
        constructing the connection/coordinator inputs is recorded onto
        ``sync_state`` the same way a failed ``run()`` is, rather than being
        lost to an unobserved thread exception.
        """

        source_lock = None

        def _assert_held() -> None:
            if owner is not None:
                owner.assert_held()
            if source_lock is not None:
                source_lock.assert_held()

        def _on_progress(stage: str, message: str, pct: int) -> None:
            _assert_held()
            try:
                current = self.registry.get(connection_id).sync_state or SyncState()
                if current.status != "running":
                    return
                state = dataclasses.replace(
                    current,
                    status="running" if stage not in {"succeeded", "failed"} else stage,
                    run_id=run_id,
                    stage=stage,
                    stage_message=message,
                    progress_pct=pct,
                    message=message,
                )
                self._save_operation_state(
                    connection_id,
                    sync_state=state,
                    expected_sync_state=current,
                    expected_run_id=run_id,
                    assert_source_lock_held=_assert_held,
                )
            except Exception:
                logger.debug("Unable to persist sync progress for %s", log_ref(connection_id), exc_info=True)

        def _record_failure(exc: Exception, guard: Callable[[], None]) -> None:
            message = str(exc).strip() or exc.__class__.__name__
            current = self.registry.get(connection_id).sync_state or SyncState()
            if current.run_id != run_id:
                logger.warning(
                    "Discarded stale sync result for %s (run_id=%s)", log_ref(connection_id), run_id
                )
                return
            failed_state = dataclasses.replace(
                current,
                status="failed",
                run_id=run_id,
                last_failed_at=_iso(self.clock()),
                attempts=current.attempts + 1,
                stage="failed",
                stage_message=message,
                progress_pct=100,
                message=message,
            )
            self._save_operation_state(
                connection_id,
                sync_state=failed_state,
                expected_run_id=run_id,
                assert_source_lock_held=guard,
            )

        try:
            lease = (
                renewing_run_lock(RunLock(self.source_lock_root))
                if self.source_lock_root is not None
                else nullcontext()
            )
            with lease as source_lock:
                if source_lock is not None and is_onelake_uri(self.registry.root):
                    self.registry.fence_source_run(_assert_held)
                try:
                    connection = self.registry.get(connection_id)
                    _result, state = self.sync_coordinator.run(
                        connection,
                        mode=mode,
                        run_id=run_id,
                        progress_callback=_on_progress,
                        **(
                            {"assert_source_lock_held": _assert_held}
                            if source_lock is not None
                            else {}
                        ),
                    )
                    _assert_held()
                    health = self.health.from_sync(connection, state)
                    _assert_held()
                    self._save_operation_state(
                        connection_id,
                        sync_state=state,
                        health=health,
                        expected_run_id=run_id,
                        assert_source_lock_held=_assert_held,
                    )
                except LeaseLostError:
                    raise
                except Exception as exc:  # noqa: BLE001 - background job: record failure
                    _record_failure(exc, _assert_held)
        except LeaseLostError:
            logger.warning(
                "Sync lease lost for %s (run_id=%s); leaving state for reconciliation",
                log_ref(connection_id),
                run_id,
                exc_info=True,
            )
        except Exception as exc:  # noqa: BLE001 - background job: record, don't raise
            try:
                if source_lock is None:
                    _record_failure(exc, _assert_held)
                else:
                    logger.exception(
                        "Sync failed after releasing the source lease for %s", log_ref(connection_id)
                    )
            except Exception:
                logger.exception("Unable to persist failed sync state for %s", log_ref(connection_id))
        finally:
            if ownership is not None:
                try:
                    ownership.close()
                except Exception:
                    logger.exception("Unable to release sync ownership for %s", log_ref(connection_id))
            with self._live_run_ids_lock:
                self._live_run_ids.discard(run_id)

    def _save_operation_state(
        self,
        connection_id: str,
        *,
        sync_state: SyncState | None = None,
        health: Any = None,
        expected_sync_state: SyncState | None | object = _UNSET,
        expected_run_id: str | None = None,
        assert_source_lock_held: Callable[[], None] | None = None,
    ) -> SubscriptionConnection:
        for _ in range(3):
            try:
                current, revision, snapshot = self.registry.get_with_snapshot(connection_id)
            except RegistryConflictError:
                continue
            if assert_source_lock_held is not None:
                assert_source_lock_held()
            if expected_sync_state is not _UNSET and current.sync_state != expected_sync_state:
                raise RegistryConflictError(
                    f"Connection '{connection_id}' sync state changed; reload and retry"
                )
            if expected_run_id is not None and (
                current.sync_state is None or current.sync_state.run_id != expected_run_id
            ):
                raise RegistryConflictError(
                    f"Connection '{connection_id}' sync is owned by a different run"
                )
            updated = _replace(
                current,
                sync_state=sync_state or current.sync_state,
                health=health or current.health,
            )
            try:
                return self.registry.save(
                    updated, expected_revision=revision, expected_snapshot=snapshot
                )
            except RegistryConflictError:
                continue
        raise RegistryConflictError(
            f"Connection '{connection_id}' changed repeatedly while saving operation state"
        )

    def health_report(self, connection_id: str | None = None) -> dict[str, Any]:
        connections = (
            [self.registry.get(connection_id)] if connection_id else self.registry.list()
        )
        connections = [self._reconcile_if_orphaned(connection) for connection in connections]
        summaries = []
        for connection in connections:
            durable_run = self._durable_run_projection(connection.connection_id)
            projected_sync = self._project_durable_sync(
                connection.sync_state or SyncState(),
                durable_run,
            )
            projected = _replace(connection, sync_state=projected_sync)
            summary = self.health.summarize(
                projected,
                self.sync_coordinator.freshness(projected_sync),
            )
            summary["durable_run"] = durable_run
            summaries.append(summary)
        counts: dict[str, int] = {}
        for summary in summaries:
            counts[summary["overall"]] = counts.get(summary["overall"], 0) + 1
        return {
            "generated_at": _iso(self.clock()),
            "total": len(summaries),
            "status_counts": counts,
            "connections": summaries,
        }

    def _durable_run_projection(
        self, connection_id: str
    ) -> dict[str, Any] | None:
        run = self.ontology_run_store.latest_for_connection(connection_id)
        if run is None:
            return None
        checkpoint = run.get("checkpoint")
        if not isinstance(checkpoint, dict):
            checkpoint = {}
        payload = checkpoint.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        return {
            "run_id": run["run_id"],
            "status": run["status"],
            "revision": run["revision"],
            "source_generation_id": run["source_generation_id"],
            "checkpoint": str(checkpoint.get("name") or run["status"]),
            "created_at": run.get("created_at"),
            "updated_at": run.get("updated_at"),
            "failure_class": run.get("failure_class") or None,
            "message": run.get("message") or None,
            "generation_id": payload.get("generation_id"),
            "active_generation": payload.get("active_generation"),
            "pointer_etag": payload.get("pointer_etag"),
            "fabric_run_id": payload.get("fabric_run_id"),
            "fabric_status": payload.get("fabric_status"),
        }

    @staticmethod
    def _project_durable_sync(
        legacy: SyncState,
        durable_run: dict[str, Any] | None,
    ) -> SyncState:
        if durable_run is None:
            return legacy
        durable_updated = _parse_optional_timestamp(durable_run.get("updated_at"))
        legacy_updated = max(
            (
                value
                for value in (
                    _parse_optional_timestamp(legacy.last_synced_at),
                    _parse_optional_timestamp(legacy.last_successful_sync_at),
                    _parse_optional_timestamp(legacy.last_failed_at),
                    _parse_optional_timestamp(legacy.started_at),
                )
                if value is not None
            ),
            default=None,
        )
        if (
            legacy_updated is not None
            and durable_updated is not None
            and legacy_updated > durable_updated
        ):
            return legacy
        durable_status = str(durable_run["status"])
        if durable_status in {"queued", "running", "retrying"}:
            return legacy
        status = {
            "succeeded": "succeeded",
            "failed": "failed",
            "cancelled": "failed",
        }.get(durable_status, "running")
        terminal = status in {"succeeded", "failed"}
        checkpoint = str(durable_run["checkpoint"])
        if status == "succeeded":
            message = "Ontology publication completed"
        elif status == "failed":
            message = str(
                durable_run.get("message") or "Ontology publication failed"
            )
        elif checkpoint == "queued":
            # The scheduled coordinator claims queued runs on a fixed cadence,
            # but governed publication may stay queued for a long time (up to
            # the shadow-mode review window) rather than seconds/minutes.
            # Say so explicitly instead of implying an imminent sync.
            message = (
                "Ontology publication queued: awaiting the scheduled "
                "coordinator pass. Publication is governed and may remain "
                "queued for an extended review period (up to the full "
                "shadow-mode validation window) before it advances."
            )
        else:
            message = f"Ontology publication {checkpoint.replace('_', ' ')}"
        return SyncState(
            status=status,
            last_synced_at=(
                str(durable_run["updated_at"]) if terminal else legacy.last_synced_at
            ),
            last_successful_sync_at=(
                str(durable_run["updated_at"])
                if status == "succeeded"
                else legacy.last_successful_sync_at
            ),
            last_failed_at=(
                str(durable_run["updated_at"])
                if status == "failed"
                else legacy.last_failed_at
            ),
            run_id=str(durable_run["run_id"]),
            started_at=str(durable_run["created_at"]),
            source_version=str(durable_run["source_generation_id"]),
            record_count=legacy.record_count,
            attempts=max(legacy.attempts, 1),
            message=message,
            stage=checkpoint,
            stage_message=message,
            progress_pct=100 if terminal else (0 if durable_status == "queued" else 50),
        )

    def _set_active(self, connection_id: str, active: bool) -> dict[str, Any]:
        connection, revision, snapshot = self.registry.get_with_snapshot(connection_id)
        if active:
            # A registry change after the read above fails the revision check in save.
            _ensure_subscription_free(
                self.registry,
                connection.connection_id,
                connection.tenant_id,
                connection.subscription_id,
            )
        updated = _replace(
            connection,
            is_active=active,
            metadata={
                **connection.metadata,
                "updated_at": _iso(self.clock()),
                "disabled_at": None if active else _iso(self.clock()),
            },
        )
        self.registry.save(updated, expected_revision=revision, expected_snapshot=snapshot)
        return self.detail(connection.connection_id)

    def _summary(self, connection: SubscriptionConnection) -> dict[str, Any]:
        business = self.registry.metadata_for(connection)
        sync_state = connection.sync_state or SyncState()
        return redact_mapping(
            {
                "connection_id": connection.connection_id,
                "name": connection.name,
                "tenant_id": connection.tenant_id,
                "subscription_id": connection.subscription_id,
                "scope_key": connection.scope_key,
                "is_active": connection.is_active,
                "business_service": business.business_service,
                "application": business.application,
                "environment": business.environment,
                "owner": business.project_owner,
                "support_team": business.support_team,
                "criticality": business.criticality,
                "region": business.region,
                # sync_status is read from the same disk-cached registry as
                # every other field in this summary, so it can lag live state
                # by a few minutes during an in-flight sync — but omitting it
                # entirely left the connections table showing "unknown" for
                # every connection, which is worse than briefly-stale status.
                "sync_status": sync_state.status,
                "sync_record_count": sync_state.record_count,
                "last_synced_at": sync_state.last_synced_at,
                "last_successful_sync_at": sync_state.last_successful_sync_at,
                "health_status": connection.health.status if connection.health else "unknown",
            }
        )


def _environment_mappings(
    connection_id: str, tenant_id: str, subscription_id: str, metadata: BusinessMetadata
) -> tuple[EnvironmentMapping, ...]:
    if not metadata.environment:
        return ()
    return (
        EnvironmentMapping(
            connection_id=connection_id,
            environment_name=metadata.environment,
            subscription_id=subscription_id,
            tenant_id=tenant_id,
            mapping_type="subscription",
            source="onboarding",
            confidence=1.0,
            metadata={"assigned_by": "subscription_onboarding"},
        ),
    )


def _business_linkages(
    connection_id: str, metadata: BusinessMetadata
) -> tuple[BusinessServiceLinkage, ...]:
    if not metadata.business_service:
        return ()
    return (
        BusinessServiceLinkage(
            connection_id=connection_id,
            business_service_id=metadata.business_service,
            environment_name=metadata.environment,
            application_ids=(metadata.application,) if metadata.application else (),
            confidence=1.0,
        ),
    )


def _replace(connection: SubscriptionConnection, **changes: Any) -> SubscriptionConnection:
    fields = {
        "connection_id": connection.connection_id,
        "name": connection.name,
        "tenant_id": connection.tenant_id,
        "subscription_id": connection.subscription_id,
        "credential": connection.credential,
        "sync_state": connection.sync_state,
        "health": connection.health,
        "environment_mappings": connection.environment_mappings,
        "business_service_linkages": connection.business_service_linkages,
        "is_active": connection.is_active,
        "metadata": connection.metadata,
    }
    fields.update(changes)
    return SubscriptionConnection(**fields)


def _validate_connection_id(value: str) -> str:
    identifier = str(value or "").strip().casefold()
    if not _CONNECTION_ID.match(identifier):
        raise OnboardingError(
            "connection_id must be 2-63 characters of lowercase letters, digits, hyphen, or underscore"
        )
    return identifier


def _validate_guid(value: str, field_name: str) -> str:
    text = str(value or "").strip()
    if not _GUID.match(text):
        raise OnboardingError(f"{field_name} must be a GUID")
    return text


def _ensure_addable(
    registry: ConnectionRegistry,
    connection_id: str,
    tenant_id: str,
    subscription_id: str,
) -> None:
    if registry.exists(connection_id):
        raise DuplicateConnectionError(
            f"Subscription connection '{connection_id}' already exists"
        )
    _ensure_subscription_free(registry, connection_id, tenant_id, subscription_id)


def _ensure_subscription_free(
    registry: ConnectionRegistry,
    connection_id: str,
    tenant_id: str,
    subscription_id: str,
) -> None:
    """Reject a second active connection for one subscription.

    Exposure closes patch findings from other connections on this guarantee.
    """
    for existing in registry.list():
        if (
            existing.connection_id != connection_id
            and existing.subscription_id.casefold() == subscription_id.casefold()
            and existing.tenant_id.casefold() == tenant_id.casefold()
            and existing.is_active
        ):
            raise DuplicateConnectionError(
                f"Subscription {subscription_id} is already onboarded as "
                f"'{existing.connection_id}'"
            )


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_optional_timestamp(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


__all__ = ["OnboardingError", "SubscriptionOnboardingService"]
