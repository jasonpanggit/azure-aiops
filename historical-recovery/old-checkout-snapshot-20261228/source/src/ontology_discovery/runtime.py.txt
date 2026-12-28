"""Production composition for finite, durable ontology coordinator passes."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import math
import os
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from fabric.dataset_mapper import InventoryDatasetMapper
from onboarding.config import ConnectorConfig
from onboarding.credentials import CredentialResolver, default_secret_provider
from onboarding.ingestion_service import IngestionService
from onboarding.inventory_coverage import (
    InventoryCoverageError,
    cost_retry_boundary,
    validate_inventory_coverage,
)
from onboarding.registry import (
    ConnectionNotFoundError,
    ConnectionRegistry,
    RegistrySnapshot,
    serialize_registry_connection,
)
from onboarding.runtime import build_connection_ingestion
from ontology.ontology_validator import OntologyValidator
from ontology.subscription_connection import CredentialReference, SubscriptionConnection
from storage.fs import is_onelake_uri
from storage.onelake_documents import DocumentConflictError, OneLakeDocumentStore
from storage.root_identity import capability_roots_are_disjoint

from .command_intake import (
    MANUAL_RUN,
    MARK_FULL_RECONCILIATION_DUE,
    CommandConflict,
    CoordinatorCommandConsumer,
    scope_receipt,
)
from .contracts import (
    FIXTURE_CONTROL_STATUSES,
    FIXTURE_SOURCE_MIRROR_MODE,
    Curator,
    fixture_control_records,
    is_canonical_fixture_identity,
)
from .contracts import (
    FIXTURE_ROLES as _FIXTURE_ROLES,
)
from .coordinator import (
    BoundedEvidenceProcessor,
    ProposalPolicyCoordinator,
)
from .curator import OntologyCurator
from .diagnostics import timed_stage
from .dispatch_store import CoordinatorDispatchView, PublisherDispatchStore
from .evidence_projection import project_application_dependency_evidence
from .incremental import (
    apply_incremental_graph,
    classify_incremental,
    graph_row_hashes,
    normalize_graph_state,
)
from .maintenance_admission import (
    MaintenanceAdmission,
    MaintenanceAuthorizer,
    vocabulary_fingerprint,
)
from .maintenance_consumers import (
    BudgetLedger,
    cost_usd,
)
from .maintenance_relationships import FirstAdmissionLedger
from .maintenance_release import (
    PURPOSE_OFFLINE,
    MaintenanceConfigError,
    MaintenanceReleaseReader,
    build_production_reader,
)
from .monitor_evidence import (
    MonitorBindingMap,
    MonitorIdentityBindings,
    build_monitor_identity_bindings,
    read_application_dependency_rows,
)
from .planner_capabilities import PlannerSelection, select_planner
from .policy import ProposalPolicy
from .source_binding import (
    INVENTORY_GRAPH_DATASETS as _INVENTORY_GRAPH_DATASETS,
)
from .source_binding import (
    INVENTORY_PROOF_DATASETS as _INVENTORY_PROOF_DATASETS,
)
from .source_binding import (
    build_source_binding,
    source_root_digest,
    validate_source_home,
)
from .store import (
    RUN_FAILED,
    RUN_RETRYING,
    RUN_SUCCEEDED,
    OntologyRunStore,
    RunClaimConflict,
    RunDeadlineExceeded,
    RunLeaseLost,
)

logger = logging.getLogger(__name__)

_ALLOWED_RUNTIME_MODES = frozenset({"production", "validation"})
_FORBIDDEN_COORDINATOR_ENV = frozenset(
    {
        "AIOPS_ONTOLOGY_PUBLICATION_HOME",
        "AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID",
        "AIOPS_PUBLISHER_CREDENTIAL",
    }
)
_FIXTURE_DOCUMENT = "ontology/validation-fixtures.json"
_PUBLICATION_WAIT_SECONDS = 30


def _fixture_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _legacy_fixture_template_hash() -> str:
    return _hash_json({"roles": _FIXTURE_ROLES, "count": 3, "version": 1})


class PreviousPublicationPending(InventoryCoverageError):
    """A committed predecessor has not finished publication yet."""


def validate_capability_roots(
    *,
    connection_home: str,
    command_home: str,
    state_home: str,
    dispatch_home: str,
) -> dict[str, str]:
    """Validate exact coordinator roots and reject authority aliasing."""

    roots = {
        "connection_home": _required(connection_home, "AIOPS_CONNECTION_HOME"),
        "command_home": _required(command_home, "AIOPS_ONTOLOGY_COMMAND_HOME"),
        "state_home": _required(state_home, "AIOPS_ONTOLOGY_STATE_HOME"),
        "dispatch_home": _required(dispatch_home, "AIOPS_ONTOLOGY_DISPATCH_HOME"),
    }
    if not capability_roots_are_disjoint(roots.values()):
        raise ValueError(
            "Coordinator capability roots must be pairwise distinct and non-overlapping"
        )
    return roots


@dataclass(frozen=True)
class ProductionRuntimeConfig:
    """Fail-closed coordinator configuration with no publication capability."""

    runtime_mode: str
    connection_home: str
    command_home: str
    state_home: str
    dispatch_home: str
    foundry_endpoint: str
    agent_name: str
    agent_version: str
    connector_config_path: str
    source_home: str = ""

    @classmethod
    def from_environ(
        cls, environ: Mapping[str, str] | None = None
    ) -> ProductionRuntimeConfig:
        values = dict(os.environ if environ is None else environ)
        runtime_mode = _required(
            values.get("AIOPS_ONTOLOGY_ENVIRONMENT")
            or values.get("AIOPS_RUNTIME_MODE"),
            "AIOPS_ONTOLOGY_ENVIRONMENT",
        ).casefold()
        if runtime_mode not in _ALLOWED_RUNTIME_MODES:
            raise ValueError(
                "AIOPS_ONTOLOGY_ENVIRONMENT must be production or validation"
            )
        for forbidden in _FORBIDDEN_COORDINATOR_ENV:
            if str(values.get(forbidden) or "").strip():
                raise ValueError(
                    "Coordinator publication roots and publisher credentials are forbidden"
                )
        roots = validate_capability_roots(
            connection_home=values.get("AIOPS_CONNECTION_HOME", ""),
            command_home=values.get("AIOPS_ONTOLOGY_COMMAND_HOME", ""),
            state_home=values.get("AIOPS_ONTOLOGY_STATE_HOME", ""),
            dispatch_home=values.get("AIOPS_ONTOLOGY_DISPATCH_HOME", ""),
        )
        if runtime_mode == "production":
            for name, value in roots.items():
                if not is_onelake_uri(value):
                    env_name = {
                        "connection_home": "AIOPS_CONNECTION_HOME",
                        "command_home": "AIOPS_ONTOLOGY_COMMAND_HOME",
                        "state_home": "AIOPS_ONTOLOGY_STATE_HOME",
                        "dispatch_home": "AIOPS_ONTOLOGY_DISPATCH_HOME",
                    }[name]
                    raise ValueError(f"{env_name} must be an explicit OneLake URI")
        source_home = str(values.get("AIOPS_CONNECTOR_OUTPUT_DIR") or "").strip()
        if runtime_mode == "production" or source_home:
            source_home = validate_source_home(
                source_home,
                capability_roots=roots.values(),
                production=runtime_mode == "production",
            )
        return cls(
            runtime_mode=runtime_mode,
            **roots,
            foundry_endpoint=_foundry_endpoint(
                values.get("FOUNDRY_PROJECT_ENDPOINT")
            ),
            agent_name=_required(
                values.get("FOUNDRY_ONTOLOGY_AGENT_NAME"),
                "FOUNDRY_ONTOLOGY_AGENT_NAME",
            ),
            agent_version=_required(
                values.get("FOUNDRY_ONTOLOGY_AGENT_VERSION"),
                "FOUNDRY_ONTOLOGY_AGENT_VERSION",
            ),
            connector_config_path=_required(
                values.get("AIOPS_CONFIG_PATH"), "AIOPS_CONFIG_PATH"
            ),
            source_home=source_home,
        )


class CoordinatorIntakeAdapter:
    """Claim untrusted intent and reauthorize it before authoritative writes."""

    def __init__(
        self,
        *,
        registry: ConnectionRegistry,
        commands: CoordinatorCommandConsumer,
        run_store: OntologyRunStore,
        source_generation: Callable[[SubscriptionConnection], str],
        environment: str = "production",
        owner: str = "ontology-coordinator-intake",
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._registry = registry
        self._commands = commands
        self._run_store = run_store
        self._source_generation = source_generation
        self._environment = environment.casefold()
        self._owner = _required(owner, "owner")
        self._now = now or (lambda: datetime.now(UTC))

    def process_one(self) -> dict[str, int]:
        moment = self._now()
        due = self._commands.list_due(now=moment, limit=1)
        counts = {"accepted": 0, "denied": 0, "contended": 0}
        if not due:
            return counts
        candidate = due[0]
        try:
            claimed = self._commands.claim(
                candidate["command_id"],
                expected_revision=candidate["revision"],
                owner=self._owner,
                now=moment,
            )
        except CommandConflict:
            counts["contended"] = 1
            return counts

        connection, reason_code = self._authorize(claimed, moment)
        if connection is None:
            self._commands.deny(
                claimed["command_id"],
                expected_revision=claimed["revision"],
                owner=self._owner,
                reason_code=reason_code,
                authorization_audit=_authorization_audit(
                    claimed, outcome="denied", reason_code=reason_code
                ),
                now=moment,
            )
            counts["denied"] = 1
            return counts

        try:
            if claimed["type"] == MANUAL_RUN:
                self._run_store.get_or_create_run(
                    connection_id=connection.connection_id,
                    source_generation_id=self._source_generation(connection),
                    trigger="manual",
                    requested_by=claimed["actor_hash"],
                    metadata={"command_id": claimed["command_id"]},
                    now=moment,
                )
            elif claimed["type"] == MARK_FULL_RECONCILIATION_DUE:
                self._run_store.mark_full_reconciliation_due(
                    connection_id=connection.connection_id,
                    command_id=claimed["command_id"],
                    actor_hash=claimed["actor_hash"],
                    reason=claimed["reason"],
                    cadence_seconds=claimed.get("cadence_seconds"),
                    expected_revision=int(
                        claimed["expected_cadence_revision"]
                    ),
                    now=moment,
                )
            else:  # Defensive: the typed consumer should never return rollback.
                raise ValueError("unsupported_coordinator_command")
        except Exception:  # noqa: BLE001 - denial must cover storage/provider failures
            self._commands.deny(
                claimed["command_id"],
                expected_revision=claimed["revision"],
                owner=self._owner,
                reason_code="authoritative_write_failed",
                authorization_audit=_authorization_audit(
                    claimed,
                    outcome="denied",
                    reason_code="authoritative_write_failed",
                ),
                now=moment,
            )
            counts["denied"] = 1
            return counts
        self._commands.complete(
            claimed["command_id"],
            expected_revision=claimed["revision"],
            owner=self._owner,
            authorization_audit=_authorization_audit(
                claimed, outcome="authorized", reason_code=""
            ),
            now=moment,
        )
        counts["accepted"] = 1
        return counts

    def _authorize(
        self, command: Mapping[str, Any], moment: datetime
    ) -> tuple[SubscriptionConnection | None, str]:
        if datetime.fromisoformat(command["expires_at"]) <= moment:
            return None, "command_expired"
        expected_action = (
            "ontology.discovery.run"
            if command["type"] == MANUAL_RUN
            else "ontology.discovery.maintenance"
        )
        if command["action"] != expected_action:
            return None, "action_mismatch"
        try:
            connection = self._registry.get(command["connection_id"])
        except ConnectionNotFoundError:
            return None, "connection_not_found"
        if not connection.is_active:
            return None, "connection_inactive"
        configured_environment = str(
            connection.metadata.get("environment") or ""
        ).strip().casefold()
        if configured_environment and configured_environment != self._environment:
            return None, "environment_mismatch"
        if connection.metadata.get("ontology_discovery_enabled") is False:
            return None, "connection_not_eligible"
        if command["effective_scope_hash"] != scope_receipt(
            connection, expected_action
        ):
            return None, "scope_receipt_mismatch"
        return connection, ""


class EligibleConnectionScheduler:
    """One-member pass over a durable immutable eligible-set epoch."""

    def __init__(
        self,
        *,
        registry: ConnectionRegistry,
        run_store: OntologyRunStore,
        processor: Callable[
            [SubscriptionConnection, Mapping[str, Any]],
            Awaitable[Mapping[str, Any]],
        ],
        source_generation: Callable[[SubscriptionConnection], str],
        owner: str,
        environment: str = "production",
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.registry = registry
        self.run_store = run_store
        self.processor = processor
        self.source_generation = source_generation
        self.owner = _required(owner, "owner")
        self.environment = environment.casefold()
        self.now = now or (lambda: datetime.now(UTC))

    async def run_once(self, *, limit: int = 1) -> dict[str, int | bool]:
        if int(limit) != 1:
            raise ValueError("production coordinator limit must be exactly 1")
        moment = self.now()
        eligible, revision = self._eligible_snapshot()
        maintenance_discriminators = {
            connection.connection_id: self.run_store.maintenance_run_discriminator(
                connection.connection_id
            )
            for connection in eligible
        }
        pending_maintenance = sorted(
            (connection_id, discriminator)
            for connection_id, discriminator in maintenance_discriminators.items()
            if discriminator
        )
        maintenance_epoch_discriminator = (
            _hash_json(pending_maintenance) if pending_maintenance else ""
        )
        registry_hash = _hash_json(
            [connection.to_dict() for connection in eligible]
        )
        epoch = self.run_store.ensure_eligible_epoch(
            member_ids=[connection.connection_id for connection in eligible],
            registry_revision=revision,
            registry_hash=registry_hash,
            now=moment,
            epoch_discriminator=maintenance_epoch_discriminator,
        )
        counts: dict[str, int | bool] = {
            "selected": 0,
            "processed": 0,
            "retrying": 0,
            "failed": 0,
            "excluded": 0,
            "duplicates": 0,
            "epoch_drained": epoch["status"] == "drained",
        }
        member = self.run_store.claim_next_epoch_member(
            epoch["epoch_id"], now=moment
        )
        logger.info(
            "ontology_selection epoch_id=%s epoch_status=%s member_count=%d "
            "cursor_before=%s cursor_after=%s selected_connection_id=%s",
            epoch["epoch_id"], epoch["status"], len(epoch["member_order"]),
            member.get("selection_cursor_before") if member else epoch["cursor"],
            member.get("selection_cursor_after") if member else epoch["cursor"],
            member["connection_id"] if member else "none",
        )
        if member is None:
            latest = self.run_store.active_or_latest_epoch()
            counts["epoch_drained"] = bool(
                latest and latest["status"] == "drained"
            )
            return counts
        counts["selected"] = 1
        connection_id = member["connection_id"]
        try:
            connection = self.registry.get(connection_id)
        except ConnectionNotFoundError:
            return self._exclude(epoch["epoch_id"], connection_id, "connection_deleted", moment, counts)
        reason = self._ineligible_reason(connection)
        if reason:
            return self._exclude(epoch["epoch_id"], connection_id, reason, moment, counts)

        credential = connection.credential
        logger.info(
            "ontology_connection_identity connection_id=%s credential_kind=%s "
            "credential_active=%s client_matches_platform_mi=%s subscription_configured=%s",
            connection.connection_id,
            credential.kind if credential and credential.kind in {
                "service_principal", "managed_identity",
            } else "unsupported",
            bool(credential and credential.active),
            bool(
                credential and credential.client_id
                and os.environ.get("AZURE_CLIENT_ID")
                and credential.client_id == os.environ["AZURE_CLIENT_ID"]
            ),
            bool(connection.subscription_id),
        )
        authorization = scope_receipt(connection, "ontology.discovery.run")
        source_generation_id = self.source_generation(connection)
        maintenance_discriminator = maintenance_discriminators.get(
            connection.connection_id
        )
        run, created = self.run_store.get_or_create_run(
            connection_id=connection.connection_id,
            source_generation_id=source_generation_id,
            trigger="scheduled",
            requested_by=self.owner,
            run_discriminator=maintenance_discriminator or "",
            now=moment,
        )
        if not created and run["status"] == RUN_SUCCEEDED:
            updated = self.run_store.record_epoch_outcome(
                epoch["epoch_id"],
                connection_id,
                outcome="duplicate",
                reason_code="logical_run_already_completed",
                actor=self.owner,
                authorization_receipt=authorization,
                now=moment,
            )
            counts["duplicates"] = 1
            counts["epoch_drained"] = updated["status"] == "drained"
            return counts
        if not created and run["status"] == RUN_FAILED:
            updated = self.run_store.record_epoch_outcome(
                epoch["epoch_id"],
                connection_id,
                outcome="exhausted_failure",
                reason_code="logical_run_attempts_exhausted",
                actor=self.owner,
                authorization_receipt=authorization,
                now=moment,
            )
            counts["failed"] = 1
            counts["epoch_drained"] = updated["status"] == "drained"
            return counts
        try:
            if datetime.fromisoformat(str(run["deadline_at"])) <= moment:
                self.run_store.expire(
                    run["run_id"],
                    expected_revision=run["revision"],
                    actor=self.owner,
                    now=moment,
                )
                updated = self.run_store.record_epoch_outcome(
                    epoch["epoch_id"],
                    connection_id,
                    outcome="exhausted_failure",
                    reason_code="run_deadline_exceeded",
                    actor=self.owner,
                    authorization_receipt=authorization,
                    now=moment,
                )
                counts["failed"] = 1
                counts["epoch_drained"] = updated["status"] == "drained"
                return counts
            claimed = self.run_store.claim(
                run["run_id"],
                expected_revision=run["revision"],
                owner=self.owner,
                lease_seconds=60,
                now=self.now,
            )
        except RunDeadlineExceeded as exc:
            failed_moment = datetime.fromisoformat(exc.record["updated_at"])
            updated = self.run_store.record_epoch_outcome(
                epoch["epoch_id"],
                connection_id,
                outcome="exhausted_failure",
                reason_code="run_deadline_exceeded",
                actor=self.owner,
                authorization_receipt=authorization,
                now=failed_moment,
            )
            counts["failed"] = 1
            counts["epoch_drained"] = updated["status"] == "drained"
            return counts
        except RunClaimConflict as exc:
            moment = self.now()
            retry_at = moment + timedelta(seconds=1)
            if exc.record.get("status") == RUN_RETRYING and exc.record.get("next_attempt_at"):
                not_before = datetime.fromisoformat(str(exc.record["next_attempt_at"]))
                deadline = datetime.fromisoformat(str(exc.record["deadline_at"]))
                retry_at = max(retry_at, min(not_before, deadline))
            updated = self.run_store.record_epoch_outcome(
                epoch["epoch_id"],
                connection_id,
                outcome="pending",
                reason_code="run_claim_contended",
                next_attempt_at=retry_at,
                actor=self.owner,
                authorization_receipt=authorization,
                now=moment,
            )
            counts["retrying"] = 1
            counts["epoch_drained"] = updated["status"] == "drained"
            return counts
        try:
            result = await self.processor(connection, claimed)
        except PreviousPublicationPending:
            wait_moment = self.now()
            current_run = self.run_store.get(claimed["run_id"])
            retry_at = wait_moment + timedelta(
                seconds=max(_PUBLICATION_WAIT_SECONDS, self.run_store.retry_base_seconds)
            )
            outcome, reason = "pending", "previous_publication_pending"
            try:
                if not _run_lease_matches(current_run, claimed):
                    raise RunLeaseLost(claimed)
                deferred = self.run_store.defer_for_publication(
                    claimed["run_id"],
                    expected_revision=int(current_run["revision"]),
                    owner=self.owner,
                    fencing_token=claimed["fencing_token"],
                    retry_delay_seconds=max(
                        _PUBLICATION_WAIT_SECONDS, self.run_store.retry_base_seconds
                    ),
                    now=self.now,
                )
                retry_at = min(
                    datetime.fromisoformat(deferred["next_attempt_at"]),
                    datetime.fromisoformat(deferred["deadline_at"]),
                )
            except RunDeadlineExceeded:
                outcome, reason = "exhausted_failure", "run_deadline_exceeded"
            except (RunClaimConflict, RunLeaseLost):
                reason = "run_lease_lost"
            wait_moment = self.now()
            updated = self.run_store.record_epoch_outcome(
                epoch["epoch_id"],
                connection_id,
                outcome=outcome,
                reason_code=reason,
                next_attempt_at=retry_at if outcome == "pending" else None,
                actor=self.owner,
                authorization_receipt=authorization,
                now=wait_moment,
            )
            counts["retrying" if outcome == "pending" else "failed"] = 1
            counts["epoch_drained"] = updated["status"] == "drained"
            return counts
        except Exception as exc:  # noqa: BLE001 - one member cannot abort the epoch
            failure_moment = self.now()
            diagnostic = _processing_failure_diagnostic(exc)
            logger.warning(
                "ontology_processing_failure exception=%s stage=%s http_status=%s "
                "provider_code=%s exception_module=%s source_module=%s",
                type(exc).__name__,
                diagnostic["stage"],
                diagnostic["http_status"],
                diagnostic["provider_code"],
                diagnostic["exception_module"],
                diagnostic["source_module"],
            )
            current_run = self.run_store.get(claimed["run_id"])
            if not _run_lease_matches(current_run, claimed):
                updated = self.run_store.record_epoch_outcome(
                    epoch["epoch_id"],
                    connection_id,
                    outcome="pending",
                    reason_code="run_lease_lost",
                    next_attempt_at=failure_moment + timedelta(seconds=1),
                    actor=self.owner,
                    authorization_receipt=authorization,
                    now=failure_moment,
                )
                counts["lease_lost"] = 1
                counts["epoch_drained"] = updated["status"] == "drained"
                del exc
                return counts
            retry_not_before = (
                exc.retry_not_before if isinstance(exc, InventoryCoverageError) else None
            )
            retry_delay_invalid = (
                exc.retry_delay_invalid if isinstance(exc, InventoryCoverageError) else False
            )
            try:
                failed_run = self.run_store.fail(
                    claimed["run_id"],
                    expected_revision=int(current_run["revision"]),
                    owner=self.owner,
                    fencing_token=claimed["fencing_token"],
                    failure_class=(
                        "cost_retry_delay_invalid"
                        if retry_delay_invalid
                        else "connection_processing_failed"
                    ),
                    message=exc.__class__.__name__,
                    now=self.now,
                    retry_not_before=retry_not_before,
                    retryable=not retry_delay_invalid,
                )
            except RunDeadlineExceeded:
                failure_moment = self.now()
                updated = self.run_store.record_epoch_outcome(
                    epoch["epoch_id"],
                    connection_id,
                    outcome="exhausted_failure",
                    reason_code="run_deadline_exceeded",
                    actor=self.owner,
                    authorization_receipt=authorization,
                    now=failure_moment,
                )
                counts["failed"] = 1
                counts["epoch_drained"] = updated["status"] == "drained"
                del exc
                return counts
            except (RunClaimConflict, RunLeaseLost):
                failure_moment = self.now()
                updated = self.run_store.record_epoch_outcome(
                    epoch["epoch_id"],
                    connection_id,
                    outcome="pending",
                    reason_code="run_lease_lost",
                    next_attempt_at=failure_moment + timedelta(seconds=1),
                    actor=self.owner,
                    authorization_receipt=authorization,
                    now=failure_moment,
                )
                counts["lease_lost"] = 1
                counts["epoch_drained"] = updated["status"] == "drained"
                del exc
                return counts
            failure_moment = datetime.fromisoformat(failed_run["updated_at"])
            exhausted = failed_run["status"] == RUN_FAILED
            retry_at = (
                None
                if exhausted
                else min(
                    datetime.fromisoformat(str(failed_run["next_attempt_at"])),
                    datetime.fromisoformat(str(failed_run["deadline_at"])),
                )
            )
            updated = self.run_store.record_epoch_outcome(
                epoch["epoch_id"],
                connection_id,
                outcome="exhausted_failure" if exhausted else "pending",
                reason_code=(
                    "cost_retry_delay_invalid" if retry_delay_invalid
                    else "attempts_exhausted" if exhausted
                    else "retryable_failure"
                ),
                next_attempt_at=retry_at,
                actor=self.owner,
                authorization_receipt=authorization,
                now=failure_moment,
            )
            counts["failed" if exhausted else "retrying"] = 1
            counts["epoch_drained"] = updated["status"] == "drained"
            del exc  # Raw provider errors never enter closed scheduler output.
            return counts
        completion_moment = self.now()
        current_run = self.run_store.get(claimed["run_id"])
        if not _run_lease_matches(current_run, claimed):
            updated = self.run_store.record_epoch_outcome(
                epoch["epoch_id"],
                connection_id,
                outcome="pending",
                reason_code="run_lease_lost",
                next_attempt_at=completion_moment + timedelta(seconds=1),
                actor=self.owner,
                authorization_receipt=authorization,
                now=completion_moment,
            )
            counts["lease_lost"] = 1
            counts["epoch_drained"] = updated["status"] == "drained"
            return counts
        try:
            completed = self.run_store.succeed(
                claimed["run_id"],
                expected_revision=int(current_run["revision"]),
                owner=self.owner,
                fencing_token=claimed["fencing_token"],
                checkpoint="publisher_dispatch_created",
                payload={
                    **current_run["checkpoint"]["payload"],
                    **{
                        key: result[key]
                        for key in ("status", "dispatch_id")
                        if key in result
                    },
                },
                now=self.now,
            )
        except (RunDeadlineExceeded, RunClaimConflict, RunLeaseLost) as exc:
            completion_moment = self.now()
            expired = isinstance(exc, RunDeadlineExceeded)
            updated = self.run_store.record_epoch_outcome(
                epoch["epoch_id"],
                connection_id,
                outcome="exhausted_failure" if expired else "pending",
                reason_code="run_deadline_exceeded" if expired else "run_lease_lost",
                next_attempt_at=(
                    None if expired else completion_moment + timedelta(seconds=1)
                ),
                actor=self.owner,
                authorization_receipt=authorization,
                now=completion_moment,
            )
            counts["failed" if expired else "lease_lost"] = 1
            counts["epoch_drained"] = updated["status"] == "drained"
            return counts
        completion_moment = datetime.fromisoformat(completed["updated_at"])
        updated = self.run_store.record_epoch_outcome(
            epoch["epoch_id"],
            connection_id,
            outcome="succeeded",
            reason_code=str(completed["checkpoint"]["name"])[:96],
            actor=self.owner,
            authorization_receipt=authorization,
            now=completion_moment,
        )
        counts["processed"] = 1
        counts["epoch_drained"] = updated["status"] == "drained"
        return counts

    def _eligible_snapshot(
        self,
    ) -> tuple[list[SubscriptionConnection], int]:
        connections, revision = self.registry._load_with_revision()
        eligible = [
            connection
            for connection in connections.values()
            if not self._ineligible_reason(connection)
        ]
        eligible.sort(key=lambda connection: connection.connection_id.casefold())
        return eligible, revision

    def _ineligible_reason(self, connection: SubscriptionConnection) -> str:
        if not connection.is_active:
            return "connection_inactive"
        configured_environment = str(
            connection.metadata.get("environment") or ""
        ).strip().casefold()
        if configured_environment and configured_environment != self.environment:
            return "environment_mismatch"
        if connection.metadata.get("ontology_discovery_enabled") is False:
            return "connection_not_eligible"
        return ""

    def _exclude(
        self,
        epoch_id: str,
        connection_id: str,
        reason: str,
        moment: datetime,
        counts: dict[str, int | bool],
    ) -> dict[str, int | bool]:
        updated = self.run_store.record_epoch_outcome(
            epoch_id,
            connection_id,
            outcome="excluded",
            reason_code=reason,
            actor=self.owner,
            authorization_receipt=_hash_json(
                {
                    "connection_id": connection_id,
                    "environment": self.environment,
                    "action": "ontology.discovery.run",
                    "outcome": "denied",
                    "reason_code": reason,
                }
            ),
            now=moment,
        )
        counts["excluded"] = 1
        counts["epoch_drained"] = updated["status"] == "drained"
        return counts


class _CollectedEvidence:
    def __init__(self, evidence: Mapping[str, Any]) -> None:
        self._evidence = dict(evidence)

    async def collect(self, _run: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._evidence


class ProductionConnectionProcessor:
    """Real inventory → curator → hard-shadow policy → dispatch pipeline."""

    def __init__(
        self,
        *,
        store: OntologyRunStore,
        dispatch: CoordinatorDispatchView,
        connector_config: ConnectorConfig,
        curator: Curator,
        planner_selection: PlannerSelection | None = None,
        resolver: CredentialResolver | None = None,
        monitor_dependency_reader: Callable[
            [SubscriptionConnection], list[Mapping[str, Any]] | None
        ]
        | None = None,
        monitor_identity_bindings: Callable[
            [SubscriptionConnection], MonitorIdentityBindings | MonitorBindingMap
        ]
        | None = None,
        now: Callable[[], datetime] | None = None,
        maintenance: MaintenanceAdmission | None = None,
        first_admission_ledger: FirstAdmissionLedger | None = None,
        budget_ledger: BudgetLedger | None = None,
        pricing: Mapping[str, Any] | None = None,
        max_total_seconds: float = 1800.0,
        max_cost_usd: float | None = None,
        input_overhead_tokens: int | None = None,
    ) -> None:
        self.budget_ledger = budget_ledger
        self.pricing = pricing
        self.max_total_seconds = max_total_seconds
        self.max_cost_usd = max_cost_usd
        self.input_overhead_tokens = input_overhead_tokens
        if maintenance is not None and first_admission_ledger is None:
            raise MaintenanceConfigError("maintenance_first_admission_ledger_required")
        offline_budget = (
            isinstance(maintenance, MaintenanceAdmission)
            and isinstance(maintenance.reader, MaintenanceReleaseReader)
            and maintenance.reader.purpose == PURPOSE_OFFLINE
        )
        if maintenance is not None and (
            not isinstance(budget_ledger, BudgetLedger)
            or not isinstance(curator, OntologyCurator)
            or getattr(curator._request, "__func__", None) is not OntologyCurator._request
            or getattr(curator.budget_scope, "__func__", None) is not OntologyCurator.budget_scope
            or (
                not offline_budget
                and getattr(curator.propose, "__func__", None) is not OntologyCurator.propose
            )
            or not isinstance(pricing, Mapping)
            or not isinstance(pricing.get("version"), str)
            or not 1 <= len(pricing["version"]) <= 128
            or cost_usd({"input_tokens": 1, "output_tokens": 1}, pricing) is None
            or max_cost_usd is None
            or not math.isfinite(max_cost_usd) or max_cost_usd <= 0
            or not math.isfinite(max_total_seconds) or max_total_seconds <= 0
            or not isinstance(input_overhead_tokens, int)
            or isinstance(input_overhead_tokens, bool) or input_overhead_tokens < 0
        ):
            raise MaintenanceConfigError("maintenance_budget_unqualified")
        self.maintenance = maintenance
        self.first_admission_ledger = first_admission_ledger
        self.store = store
        self.dispatch = dispatch
        self.connector_config = connector_config
        self.curator = curator
        self.planner_selection = planner_selection or select_planner()
        self.planner_selection.require_supported()
        self.policy = ProposalPolicy(shadow_mode=True)
        self.policy_coordinator = ProposalPolicyCoordinator(
            store=store, policy=self.policy
        )
        self.validator = OntologyValidator()
        self.resolver = resolver or CredentialResolver(
            provider=default_secret_provider()
        )
        self.monitor_dependency_reader = monitor_dependency_reader
        self.monitor_identity_bindings = monitor_identity_bindings
        self.now = now or (lambda: datetime.now(UTC))
        self.bounded_evidence: BoundedEvidenceProcessor | None = None

    async def _source_snapshot(
        self,
        connection: SubscriptionConnection,
        run: Mapping[str, Any],
    ) -> tuple[dict[str, Any], Mapping[str, Any]]:
        snapshot = self.store.get_source_snapshot(str(run["run_id"]))
        if snapshot is not None:
            return snapshot, run
        checkpoint = run.get("checkpoint", {}).get("payload") or {}
        if checkpoint.get("source_binding") is not None or self.store.list_evidence_batches(
            run_id=str(run["run_id"])
        ):
            raise RuntimeError("existing_evidence_run_has_no_source_snapshot")
        pipeline = build_connection_ingestion(
            self.connector_config, connection, self.resolver,
            retirement_safe_partitioning=True,
        )
        cancellation = threading.Event()
        current = dict(run)

        async def keep_source_lease() -> None:
            nonlocal current
            while True:
                await asyncio.sleep(20)
                pending = asyncio.create_task(asyncio.to_thread(
                    self.store.renew_lease,
                    str(current["run_id"]),
                    expected_revision=int(current["revision"]),
                    owner=str(current["lease_owner"]),
                    fencing_token=int(current["fencing_token"]),
                    lease_seconds=60,
                    now=self.now,
                    cancellation=cancellation,
                ))
                try:
                    current = await asyncio.shield(pending)
                except asyncio.CancelledError:
                    cancellation.set()
                    outcome = (await asyncio.gather(pending, return_exceptions=True))[0]
                    if isinstance(outcome, dict):
                        current = outcome
                    raise

        def collect_inputs() -> dict[str, Any]:
            with timed_stage(logger, "source_ingestion", str(run["run_id"])):
                manifest = pipeline.run()
            logs_client = getattr(pipeline, "logs_client", None)
            monitor_reader_available = self.monitor_dependency_reader is not None or callable(
                getattr(logs_client, "query_application_dependencies", None)
            )
            logger.info(
                "ontology_source_manifest run_id=%s manifest_mapping=%s run_id_present=%s "
                "dataset_count=%d monitor_reader_configured=%s identity_bindings_configured=%s",
                run["run_id"], isinstance(manifest, Mapping),
                bool(manifest.get("runId")) if isinstance(manifest, Mapping) else False,
                len(manifest["datasets"])
                if isinstance(manifest, Mapping) and isinstance(manifest.get("datasets"), Mapping)
                else 0,
                monitor_reader_available,
                self.monitor_identity_bindings is not None or monitor_reader_available,
            )
            with timed_stage(logger, "source_inputs", str(run["run_id"])):
                return self._source_inputs(connection, pipeline, manifest)

        inputs = asyncio.create_task(asyncio.to_thread(collect_inputs))
        heartbeat = asyncio.create_task(keep_source_lease())
        try:
            done, _ = await asyncio.wait(
                (inputs, heartbeat), return_when=asyncio.FIRST_COMPLETED
            )
            if heartbeat in done:
                await heartbeat
            snapshot = await inputs
        finally:
            cancellation.set()
            heartbeat.cancel()
            # Shield the join itself so repeated cancellation cannot detach a
            # still-running ingestion thread or lease write.
            drain = asyncio.gather(heartbeat, inputs, return_exceptions=True)
            interrupted = False
            while not drain.done():
                try:
                    await asyncio.shield(drain)
                except asyncio.CancelledError:
                    interrupted = True
            if interrupted:
                raise asyncio.CancelledError
        bound = self.store.bind_source_snapshot(
            str(current["run_id"]),
            expected_revision=int(current["revision"]),
            owner=str(current["lease_owner"]),
            fencing_token=int(current["fencing_token"]),
            inputs=snapshot,
            now=self.now,
        )
        return snapshot, bound

    def _source_inputs(
        self,
        connection: SubscriptionConnection,
        pipeline: IngestionService,
        manifest: object,
    ) -> dict[str, Any]:
        if not isinstance(manifest, Mapping):
            raise TypeError("inventory_manifest_missing")
        inventory_generation = _required(
            manifest.get("runId"), "inventory_manifest.runId"
        )
        generation = pipeline.store.generation_path(inventory_generation)
        if not generation:
            raise RuntimeError("inventory_generation_missing")
        required_datasets = set(_INVENTORY_GRAPH_DATASETS)
        declared = manifest.get("datasets")
        if isinstance(declared, Mapping) and "entities/Situation" in declared:
            required_datasets.add("entities/Situation")
        verified_manifest, source_datasets = pipeline.store.read_verified_generation(
            inventory_generation, required_datasets=required_datasets
        )
        if verified_manifest != dict(manifest):
            raise RuntimeError("inventory_manifest_binding_conflict")
        observed_at = self.now()
        try:
            validate_inventory_coverage(
                manifest=verified_manifest,
                source_datasets=source_datasets,
                connection_id=connection.connection_id,
                tenant_id=connection.tenant_id,
                subscription_id=connection.subscription_id,
                observed_at=observed_at,
                now=observed_at,
            )
        except InventoryCoverageError as exc:
            retry_not_before, retry_delay_invalid = cost_retry_boundary(verified_manifest)
            if retry_not_before is not None or retry_delay_invalid:
                raise InventoryCoverageError(
                    str(exc),
                    retry_not_before=retry_not_before,
                    retry_delay_invalid=retry_delay_invalid,
                ) from exc
            raise
        datasets = InventoryDatasetMapper().load(
            generation,
            inventory_generation,
            fs=pipeline.store.fs if pipeline.store.is_remote else None,
            source_manifest=verified_manifest,
            source_datasets=source_datasets,
        )
        inventory_records = datasets.get("bronze_resources", [])
        try:
            if self.monitor_dependency_reader is not None:
                monitor_rows = self.monitor_dependency_reader(connection)
            else:
                monitor_rows = read_application_dependency_rows(
                    connection,
                    logs_client=getattr(pipeline, "logs_client", None),
                    inventory_records=inventory_records,
                )
        except Exception:
            logger.warning(
                "Application dependency telemetry unavailable; continuing with "
                "degraded advisory evidence",
                exc_info=True,
            )
            monitor_rows = None
        identity_bindings = (
            self.monitor_identity_bindings(connection)
            if self.monitor_identity_bindings is not None
            else build_monitor_identity_bindings(
                connection,
                monitor_rows,
                inventory_records,
            )
        )
        return {
            "manifest": dict(manifest),
            "source_root_digest": source_root_digest(pipeline.store.document_root),
            "source_datasets": {
                name: source_datasets[name] for name in sorted(_INVENTORY_PROOF_DATASETS)
            },
            "datasets": {
                name: datasets.get(name, [])
                for name in (
                    "ontology_entities",
                    "ontology_relationships",
                    "bronze_resources",
                )
            },
            "observed_at": observed_at.isoformat(),
            "monitor_rows": monitor_rows,
            "identity_bindings": identity_bindings,
        }

    async def __call__(
        self,
        connection: SubscriptionConnection,
        run: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        with timed_stage(logger, "source_snapshot", str(run["run_id"])):
            snapshot, run = await self._source_snapshot(connection, run)
        manifest = snapshot["manifest"]
        inventory_generation = _required(
            manifest.get("runId"), "inventory_manifest.runId"
        )
        source_datasets = snapshot.get("source_datasets")
        if not isinstance(source_datasets, Mapping):
            raise InventoryCoverageError("inventory_coverage_snapshot_missing_or_legacy")
        graph_coverage = validate_inventory_coverage(
            manifest=manifest,
            source_datasets=source_datasets,
            connection_id=connection.connection_id,
            tenant_id=connection.tenant_id,
            subscription_id=connection.subscription_id,
            observed_at=datetime.fromisoformat(snapshot["observed_at"]),
            now=self.now(),
        )
        datasets = snapshot["datasets"]
        entities = sorted(
            datasets.get("ontology_entities", []),
            key=lambda row: str(row.get("resource_id") or ""),
        )
        relationships = sorted(
            datasets.get("ontology_relationships", []),
            key=lambda row: str(row.get("resource_id") or ""),
        )
        scope = connection.scope_key.casefold()
        if self.maintenance is not None:
            entities = [
                _bind_maintenance_entity_scope(row, connection=connection)
                for row in entities
            ]
        observed_at = datetime.fromisoformat(snapshot["observed_at"])
        monitor_rows = snapshot["monitor_rows"]
        identity_bindings = snapshot["identity_bindings"]
        monitor_generation = "monitor-window-" + _hash_json(
            {
                "date": observed_at.astimezone(UTC).date().isoformat(),
                "rows": [
                    {
                        key: row.get(key)
                        for key in (
                            "TimeGenerated",
                            "Id",
                            "OperationId",
                            "_ResourceId",
                            "_SubscriptionId",
                            "AppRoleName",
                            "Target",
                            "DependencyType",
                            "Success",
                            "SyntheticSource",
                        )
                    }
                    for row in (monitor_rows or ())
                ],
            }
        )
        manifest_fingerprint = _hash_json(manifest)
        inventory_fingerprint = _hash_json(
            {
                "entities": [_hash_json(row) for row in entities],
                "relationships": [_hash_json(row) for row in relationships],
                "resources": [
                    _hash_json(row) for row in datasets.get("bronze_resources", ())
                ],
                "source_datasets": _hash_json(source_datasets),
            }
        )
        source_binding = {
            "run_source_generation_id": str(run["source_generation_id"]),
            "inventory_generation_id": inventory_generation,
            "manifest_fingerprint": manifest_fingerprint,
            "inventory_fingerprint": inventory_fingerprint,
            "monitor_generation_id": monitor_generation,
            "monitor_fingerprint": _hash_json(monitor_rows)
            if monitor_rows is not None
            else "unavailable",
            "scope": scope,
        }
        checkpoint_payload = dict(run.get("checkpoint", {}).get("payload") or {})
        prior_binding = checkpoint_payload.get("source_binding")
        if prior_binding is not None and prior_binding != source_binding:
            raise RuntimeError("inventory_source_generation_binding_conflict")
        if (
            prior_binding is None
            and self.store.list_evidence_batches(run_id=str(run["run_id"]))
        ):
            raise RuntimeError("existing_evidence_run_has_no_source_binding")
        bound_run = dict(run)
        if prior_binding is None:
            checkpoint_payload["source_binding"] = source_binding
            bound_run = self.store.checkpoint(
                str(run["run_id"]),
                expected_revision=int(run["revision"]),
                owner=str(run["lease_owner"]),
                fencing_token=int(run["fencing_token"]),
                name="source_snapshot_bound",
                payload=checkpoint_payload,
                now=self.now,
            )

        # Source projection is CPU-bound and can consume most of the claim lease.
        bound_run = await asyncio.to_thread(
            self.store.renew_lease,
            str(bound_run["run_id"]),
            expected_revision=int(bound_run["revision"]),
            owner=str(bound_run["lease_owner"]),
            fencing_token=int(bound_run["fencing_token"]),
            lease_seconds=60,
            now=self.now,
        )

        projection = project_application_dependency_evidence(
            scope=scope,
            batch_source_generation_id=str(run["source_generation_id"]),
            observed_at=observed_at,
            application_entities=entities,
            deterministic_relationships=relationships,
            inventory_records=datasets.get("bronze_resources", ()),
            app_dependency_rows=monitor_rows,
            monitor_identity_bindings=identity_bindings,
            inventory_generation_id=inventory_generation,
            monitor_generation_id=monitor_generation,
            generation_binding_verified=True,
            inventory_observed_at=_manifest_time(manifest, observed_at),
        )
        checkpoint_payload = dict(bound_run.get("checkpoint", {}).get("payload") or {})
        checkpoint_payload["source_projection"] = {
            "coverage": projection["coverage"],
            "inventory_coverage": graph_coverage["coverage"],
            "uncertainties": projection["uncertainties"],
            "candidate_count": len(projection["candidate_pairs"]),
            "evidence_count": len(projection["evidence_records"]),
        }
        bound_run = self.store.checkpoint(
            str(bound_run["run_id"]),
            expected_revision=int(bound_run["revision"]),
            owner=str(bound_run["lease_owner"]),
            fencing_token=int(bound_run["fencing_token"]),
            name="source_observations_projected",
            payload=checkpoint_payload,
            now=self.now,
        )

        lineage_key = "inventory+appdependencies:v1"
        try:
            baseline = self.store.get_committed_baseline(
                connection_id=connection.connection_id,
                scope=scope,
                lineage_key=lineage_key,
            )
        except ValueError as exc:
            raise InventoryCoverageError("inventory_predecessor_baseline_invalid") from exc
        previous_control = self.store.get_reconciliation_control(connection.connection_id)
        if baseline is None and previous_control and previous_control.get("committed_watermark"):
            raise InventoryCoverageError("inventory_predecessor_baseline_missing")
        if baseline is not None:
            predecessor = str(baseline.get("inventory_generation_id") or "")
            history_lineage = str(baseline.get("inventory_history_lineage_id") or "")
            if not predecessor or not history_lineage:
                raise InventoryCoverageError("inventory_predecessor_proof_missing_or_legacy")
            if (
                previous_control is None
                or baseline.get("committed_watermark")
                != previous_control.get("committed_watermark")
            ):
                raise InventoryCoverageError("inventory_predecessor_control_conflict")
            if predecessor == inventory_generation:
                if baseline.get("source_fingerprint") != _hash_json(source_binding):
                    raise InventoryCoverageError("inventory_predecessor_binding_conflict")
            elif (
                history_lineage != graph_coverage["history_lineage_id"]
                or predecessor not in graph_coverage["history_ancestors"]
            ):
                raise InventoryCoverageError("inventory_predecessor_generation_conflict")
            previous_dispatch = _bound_baseline_dispatch(
                self.dispatch, baseline, connection.connection_id
            )
            if baseline.get("run_id") == run["run_id"]:
                if previous_dispatch["status"] == "failed":
                    raise InventoryCoverageError("committed_dispatch_failed")
                dispatch = self._activate_committed_dispatch(previous_dispatch)
                return {"status": "dispatch_created", "dispatch_id": dispatch["dispatch_id"]}
            if previous_dispatch["status"] == "failed":
                raise InventoryCoverageError("previous_publication_failed")
            if previous_dispatch["status"] != "succeeded":
                raise PreviousPublicationPending("previous_publication_not_completed")
        control = self.store.select_reconciliation_mode(
            connection_id=connection.connection_id,
            now=observed_at,
            baseline_scope=scope,
            baseline_lineage_key=lineage_key,
        )
        source_graph = normalize_graph_state(
            entities=entities,
            relationships=relationships,
            pending_relationships=self.store.list_pending_relationships(),
        )
        delta = classify_incremental(
            previous_row_hashes=(
                dict(baseline["row_hashes"])
                if baseline is not None and control["selected_mode"] == "incremental"
                else {}
            ),
            current_row_hashes=graph_row_hashes(source_graph),
            source_generation_id=str(run["source_generation_id"]),
            observed_at=observed_at,
            freshness=graph_coverage["freshness"],
            coverage=graph_coverage["coverage"],
        )
        changed_ids = set(delta.added) | set(delta.changed)
        if control["selected_mode"] == "full":
            changed_entities = entities
            candidate_relationships = relationships
        else:
            changed_entities = [
                row
                for row in entities
                if f"entities/{str(row.get('resource_id') or '').casefold()}"
                in changed_ids
            ]
            candidate_relationships = [
                row
                for row in relationships
                if f"relationships/{str(row.get('resource_id') or '').casefold()}"
                in changed_ids
            ]
        endpoint_ids = {
            str(pair.get(field) or "").casefold()
            for pair in projection["candidate_pairs"]
            for field in ("subject_id", "object_id")
        }
        contexts = {
            str(row.get("resource_id") or "").casefold(): row for row in entities
        }
        changed_by_id = {
            str(row.get("resource_id") or "").casefold(): row
            for row in changed_entities
        }
        changed_by_id.update(
            {
                endpoint: contexts[endpoint]
                for endpoint in endpoint_ids
                if endpoint in contexts
            }
        )
        batch_entities = [
            {**row, "scope": scope, "entity_id": row["resource_id"]}
            for row in changed_by_id.values()
        ]
        deterministic_pairs = [
            {
                **row,
                "scope": scope,
                "pair_id": str(row.get("resource_id") or ""),
            }
            for row in candidate_relationships
        ]
        candidate_pairs = _merge_candidate_pairs(
            deterministic_pairs, projection["candidate_pairs"]
        )
        evidence_records = projection["evidence_records"]
        evidence = {
            "changed_entities": batch_entities,
            "candidate_pairs": candidate_pairs,
            "evidence_records": evidence_records,
            "source_generation_id": run["source_generation_id"],
            "observed_at": observed_at,
            "freshness": (
                "current" if projection["coverage"] == "complete" else "degraded"
            ),
            "coverage": projection["coverage"],
            "uncertainties": projection["uncertainties"],
            "reconciliation_mode": control["selected_mode"],
            "incremental_delta": delta.to_dict(),
        }
        logger.info(
            "ontology_source_projected run_id=%s inventory_entities=%d deterministic_relationships=%d "
            "advisory_candidates=%d evidence_records=%d coverage=%s",
            run["run_id"], len(entities), len(relationships),
            len(projection["candidate_pairs"]), len(evidence_records), projection["coverage"],
        )
        self.bounded_evidence = BoundedEvidenceProcessor(
            store=self.store,
            evidence_provider=_CollectedEvidence(evidence),
            curator=self.curator,
            planner_selection=self.planner_selection,
            now=self.now,
        )
        maintenance_denial = (
            "" if self.maintenance is None else self.maintenance.check_open("admit")
        )
        if self.maintenance is None:
            with timed_stage(logger, "bounded_dispatch", str(run["run_id"])):
                await self.bounded_evidence.advance(bound_run)
        elif not maintenance_denial:
            # Outer remaining-run deadline bounds every nested retry/repair/tool
            # attempt; late work can neither persist nor be admitted.
            remaining = (
                datetime.fromisoformat(str(bound_run["deadline_at"])) - self.now()
            ).total_seconds()
            if remaining <= 0:
                raise RuntimeError("maintenance_run_deadline_exceeded")
            try:
                # Binding is task-local; concurrent connections cannot exchange
                # usage attribution. Every nested transport retry reserves first
                # and settles in finally, including timeout/cancellation.
                assert isinstance(self.curator, OntologyCurator)
                assert self.budget_ledger is not None
                with self.curator.budget_scope(
                    str(run["run_id"]), self.budget_ledger,
                    pricing=self.pricing, max_cost_usd=self.max_cost_usd,
                    max_total_seconds=self.max_total_seconds,
                    input_overhead_tokens=self.input_overhead_tokens,
                ), timed_stage(logger, "bounded_dispatch", str(run["run_id"])):
                    await asyncio.wait_for(
                        self.bounded_evidence.advance(bound_run), timeout=remaining
                    )
            except TimeoutError:
                raise RuntimeError("maintenance_run_deadline_exceeded") from None
        # Kill/revocation: deterministic refresh continues with no new model call.
        finalization_started = time.monotonic()
        logger.info("ontology_finalization event=start run_id=%s", run["run_id"])
        proposal_records: list[dict[str, Any]] = []
        receipts_by_proposal: dict[str, Mapping[str, Any]] = {}
        with timed_stage(logger, "proposal_persistence", str(run["run_id"])):
            for batch in self.store.list_evidence_batches(run_id=run["run_id"]):
                result = batch.get("result", {})
                for proposal in result.get("proposals", ()):
                    record, _ = self.store.save_proposal(
                        proposal=proposal,
                        scope=scope,
                        source_generation_id=run["source_generation_id"],
                        schema_version="proposal-schema-v1",
                        policy_version="proposal-policy-v1",
                        now=observed_at,
                    )
                    proposal_records.append(record)
                    receipts_by_proposal[str(record["proposal_id"])] = (
                        result.get("provider_receipt") or {}
                    )
        entity_index = {
            str(row["resource_id"]).casefold(): row for row in entities
        }
        evidence_index = {
            str(row["evidence_id"]): row for row in evidence_records
        }
        with timed_stage(logger, "candidate_policy", str(run["run_id"]), proposals=len(proposal_records)):
            governed = self.policy_coordinator.build_candidate(
                proposals=proposal_records,
                deterministic_edges=relationships,
                entities=entity_index,
                evidence_records=evidence_index,
                scope=scope,
                source_generation_id=run["source_generation_id"],
            )
        candidate_relationships = governed["candidate"]
        maintenance_decisions: list[Any] = []
        maintenance_authorization: dict[str, Any] | None = None
        if self.maintenance is not None and not maintenance_denial:
            maintenance_decisions = self._admit(
                proposal_records,
                receipts_by_proposal,
                connection=connection,
                scope=scope,
                source_generation_id=str(run["source_generation_id"]),
                entity_index=entity_index,
                evidence_index=evidence_index,
            )
            observation = self.first_admission_ledger.record_source_observation(
                str(run["source_generation_id"]),
                observed_at=_manifest_time(manifest, observed_at),
                ingestion_run_id=inventory_generation,
                manifest_digest=_hash_json(manifest),
            )
            rows = self.maintenance.canonical_rows(
                maintenance_decisions,
                deterministic_edges=relationships,
                records_by_id={str(r["proposal_id"]): r for r in proposal_records},
                entities=entity_index,
                evidence_records=evidence_index,
                source_observed_at=datetime.fromisoformat(
                    observation["source_observed_at"]
                ),
                ingestion_run_id=str(observation["ingestion_run_id"]),
                first_admission=lambda rid, instant: (
                    self.first_admission_ledger.get_or_record(
                        rid,
                        instant,
                        provenance={
                            "source_generation_id": str(run["source_generation_id"]),
                            "ingestion_run_id": str(observation["ingestion_run_id"]),
                        },
                    )
                ),
                source_generation_id=str(run["source_generation_id"]),
            )
            if rows:
                candidate_relationships = [*candidate_relationships, *rows]
                admitted = [d for d in maintenance_decisions if d.admitted]
                release = admitted[0].release
                maintenance_authorization = {
                    "release_id": release.release_id,
                    "attestation_digest": release.attestation_digest,
                    "proposal_ids": sorted(d.proposal_id for d in admitted),
                    "model_edge_ids": sorted(r["resource_id"] for r in rows),
                }
        if baseline is not None:
            entities, candidate_relationships = _preserve_bounded_cost_rows(
                previous_graph=baseline["graph"],
                entities=entities,
                relationships=candidate_relationships,
                coverage=graph_coverage,
                tenant_id=connection.tenant_id,
                subscription_id=connection.subscription_id,
            )
            previous_models = {
                str(row.get("resource_id") or "").casefold()
                for row in MaintenanceAuthorizer.model_rows(
                    baseline["graph"]["relationships"]
                )
            }
            candidate_models = {
                str(row.get("resource_id") or "").casefold()
                for row in MaintenanceAuthorizer.model_rows(candidate_relationships)
            }
            if not previous_models.issubset(candidate_models):
                raise InventoryCoverageError("previous_model_relationship_authorization_unproved")
        model_ids = {
            str(row.get("resource_id") or "").casefold()
            for row in MaintenanceAuthorizer.model_rows(candidate_relationships)
        }
        authorized_model_ids = {
            str(value).casefold()
            for value in (maintenance_authorization or {}).get("model_edge_ids", ())
        }
        if model_ids != authorized_model_ids:
            raise InventoryCoverageError("candidate_model_relationship_authorization_unproved")
        with timed_stage(
            logger, "candidate_validation", str(run["run_id"]),
            entities=len(entities), relationships=len(candidate_relationships),
        ):
            report = self.validator.validate(entities, candidate_relationships)
        if not report.passed:
            raise RuntimeError("ontology_candidate_validation_failed")
        generation_id = "ontology-" + _hash_json(
            {
                "entities": entities,
                "relationships": candidate_relationships,
                "source_generation_id": run["source_generation_id"],
            }
        )[:24]
        if maintenance_authorization is not None:
            # Re-read authenticated release, kill/revocation and freshness
            # immediately before the durable dispatch.
            denial = self.maintenance.check_open("admit")
            if denial:
                raise RuntimeError("maintenance_authorization_lost:" + denial)
        admitted_ids = {d.proposal_id for d in maintenance_decisions if d.admitted}
        with timed_stage(logger, "publication_dispatch", str(run["run_id"])):
            dispatch, _ = self.dispatch.create_publish(
                run_id=run["run_id"],
                connection_id=connection.connection_id,
                source_generation_id=run["source_generation_id"],
                candidate={
                    "generation_id": generation_id,
                    "source_binding": build_source_binding(
                        connection_id=connection.connection_id,
                        tenant_id=connection.tenant_id,
                        subscription_id=connection.subscription_id,
                        logical_source_generation=str(run["source_generation_id"]),
                        ingestion_generation=inventory_generation,
                        manifest_hash=manifest_fingerprint,
                        root_hash=_required(
                            snapshot.get("source_root_digest"), "source_root_digest"
                        ),
                        observed_at=_required(snapshot.get("observed_at"), "observed_at"),
                    ),
                    "entities": entities,
                    "relationships": candidate_relationships,
                    "proposal_lineage": [
                        row["proposal_id"] for row in proposal_records
                    ],
                    "decision_lineage": [
                        f"decision:{decision.proposal_id}:"
                        + (
                            "maintenance-admitted"
                            if decision.proposal_id in admitted_ids
                            else "admitted"
                            if decision.admitted
                            else "shadow-excluded"
                        )
                        for decision in governed["decisions"]
                    ],
                    "policy_version": "proposal-policy-v1",
                    "schema_version": "ontology-generation/v1",
                    "validation": report.to_dict(),
                    **(
                        {"maintenance_authorization": maintenance_authorization}
                        if maintenance_authorization is not None
                        else {}
                    ),
                },
                now=observed_at,
                staged=True,
            )
        full_graph = normalize_graph_state(
            entities=entities,
            relationships=candidate_relationships,
            pending_relationships=self.store.list_pending_relationships(),
        )
        replay_delta = classify_incremental(
            previous_row_hashes=(
                dict(baseline["row_hashes"])
                if baseline is not None and control["selected_mode"] == "incremental"
                else {}
            ),
            current_row_hashes=graph_row_hashes(full_graph),
            source_generation_id=str(run["source_generation_id"]),
            observed_at=observed_at,
            freshness=graph_coverage["freshness"],
            coverage=graph_coverage["coverage"],
        )
        incremental_graph = apply_incremental_graph(
            previous_graph=(
                baseline["graph"]
                if baseline is not None and control["selected_mode"] == "incremental"
                else {"entities": [], "relationships": [], "pending": []}
            ),
            current_graph=full_graph,
            delta=replay_delta,
        )
        with timed_stage(logger, "reconciliation_commit", str(run["run_id"])):
            self.store.commit_reconciliation(
                connection_id=connection.connection_id,
                predecessor_watermark=control["committed_watermark"],
                committed_watermark=str(run["source_generation_id"]),
                full_graph=full_graph,
                incremental_graph=incremental_graph,
                dispatch_id=dispatch["dispatch_id"],
                baseline={
                    "scope": scope,
                    "lineage_key": lineage_key,
                    "schema_version": "ontology-graph-v1",
                    "coverage": graph_coverage["coverage"],
                    "row_hashes": graph_row_hashes(incremental_graph),
                    "graph": incremental_graph,
                    "source_fingerprint": _hash_json(source_binding),
                    "inventory_generation_id": inventory_generation,
                    "inventory_history_lineage_id": graph_coverage["history_lineage_id"],
                    "dispatch_content_hash": dispatch["content_hash"],
                },
                baseline_expected_revision=(
                    baseline["revision"] if baseline is not None else None
                ),
                run_id=str(bound_run["run_id"]),
                owner=str(bound_run["lease_owner"]),
                fencing_token=int(bound_run["fencing_token"]),
                now=self.now,
            )
        dispatch = self._activate_committed_dispatch(dispatch)
        logger.info(
            "ontology_finalization event=complete run_id=%s elapsed_ms=%.1f",
            run["run_id"], (time.monotonic() - finalization_started) * 1000,
        )
        return {"status": "dispatch_created", "dispatch_id": dispatch["dispatch_id"]}

    def _activate_committed_dispatch(
        self, dispatch: Mapping[str, Any]
    ) -> dict[str, Any]:
        if dispatch["status"] == "staged":
            candidate = dispatch["candidate"]
            rows = MaintenanceAuthorizer.model_rows(candidate["relationships"])
            if rows:
                authorization = candidate.get("maintenance_authorization")
                if (
                    self.maintenance is None
                    or self.maintenance.check_open("admit")
                    or not isinstance(authorization, Mapping)
                ):
                    raise InventoryCoverageError(
                        "committed_model_dispatch_authorization_unproved"
                    )
                release = self.maintenance.reader.read("admit")
                if (
                    authorization.get("release_id") != release.release_id
                    or authorization.get("attestation_digest") != release.attestation_digest
                    or {
                        str(row.get("resource_id") or "").casefold() for row in rows
                    }
                    != {
                        str(value).casefold()
                        for value in authorization.get("model_edge_ids", ())
                    }
                ):
                    raise InventoryCoverageError(
                        "committed_model_dispatch_authorization_unproved"
                    )
        return self.dispatch.activate_publish(
            dispatch["dispatch_id"], content_hash=dispatch["content_hash"], now=self.now()
        )


    def _admit(
        self,
        proposal_records: list[dict[str, Any]],
        receipts: Mapping[str, Mapping[str, Any]],
        *,
        connection: SubscriptionConnection,
        scope: str,
        source_generation_id: str,
        entity_index: Mapping[str, Mapping[str, Any]],
        evidence_index: Mapping[str, Mapping[str, Any]],
    ) -> list[Any]:
        assert self.maintenance is not None
        decisions = []
        for record in proposal_records:
            receipt = receipts.get(str(record["proposal_id"])) or {}
            observed = {
                "provider": str(receipt.get("selected_provider") or ""),
                "agent_version": str(receipt.get("agent_version") or ""),
                "prompt_hash": str(receipt.get("prompt_hash") or ""),
                "schema_hash": str(receipt.get("schema_hash") or ""),
                "policy_version": str(record.get("policy_version") or ""),
                "schema_version": str(record.get("schema_version") or ""),
                "definition_fingerprint": vocabulary_fingerprint(),
            }
            # Exact model is obligatory maintenance evidence: absent/empty is
            # carried as "" and denied by the admission check.
            observed["model"] = str(receipt.get("model") or "")
            decisions.append(
                self.maintenance.evaluate(
                    record,
                    entities=entity_index,
                    evidence_records=evidence_index,
                    scope=scope,
                    source_generation_id=source_generation_id,
                    review_status=str(
                        self.store.get_review(str(record["proposal_id"]))["status"]
                    ),
                    observed_lineage=observed,
                    connection=connection,
                )
            )
        return decisions


class ProductionCoordinatorRuntime:
    """Closeable production object graph for one finite process."""

    def __init__(
        self,
        *,
        config: ProductionRuntimeConfig,
        registry: ConnectionRegistry,
        run_store: OntologyRunStore,
        intake: CoordinatorIntakeAdapter,
        scheduler: EligibleConnectionScheduler,
        processor: ProductionConnectionProcessor,
        owned_curator: OntologyCurator | None = None,
    ) -> None:
        self.config = config
        self.registry = registry
        self.run_store = run_store
        self.intake = intake
        self.scheduler = scheduler
        self.processor = processor
        self._owned_curator = owned_curator

    async def run_once(self, *, limit: int = 1) -> dict[str, int | bool]:
        intake = self.intake.process_one()
        scheduled = await self.scheduler.run_once(limit=limit)
        return {
            **scheduled,
            "commands_accepted": intake["accepted"],
            "commands_denied": intake["denied"],
            "commands_contended": intake["contended"],
        }

    async def aclose(self) -> None:
        """Close only the default curator created and owned by this runtime."""
        if self._owned_curator is not None:
            await self._owned_curator.aclose()


class _FixtureControl(dict[str, Any]):
    """Mutable fixture control bound to the exact document read."""

    def __init__(self, payload: Mapping[str, Any], *, etag: str | None) -> None:
        super().__init__(payload)
        self.etag = etag
        self.persisted_revision = self["revision"]
        self.persisted_fence = self["last_fence"]


class ValidationFixtureLifecycle:
    """Server-owned three-record validation fixture lifecycle."""

    def __init__(
        self,
        *,
        connection_home: str,
        source_connection_home: str,
        fixture_home: str,
        state_home: str,
        environment: str,
        owner_id: str,
        tenant_id: str,
        subscription_id: str,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if environment.strip().casefold() != "validation":
            raise PermissionError("validation fixture lifecycle requires validation")
        connection_home = _required(connection_home, "connection_home")
        source_connection_home = _required(
            source_connection_home, "AIOPS_SOURCE_CONNECTION_HOME"
        )
        fixture_home = _required(fixture_home, "fixture_home")
        state_home = _required(state_home, "state_home")
        if not capability_roots_are_disjoint(
            (connection_home, source_connection_home, fixture_home, state_home)
        ):
            raise ValueError(
                "fixture capability roots must be pairwise distinct and non-overlapping"
            )
        self.registry = ConnectionRegistry(connection_home, require_unique_ids=True)
        self.source_registry = ConnectionRegistry(source_connection_home, require_unique_ids=True)
        self.documents = OneLakeDocumentStore(fixture_home)
        self.state = OntologyRunStore(
            state_home,
            document_store=OneLakeDocumentStore(state_home),
        )
        self.owner_id = _required(owner_id, "owner_id")
        self.owner_hash = hashlib.sha256(self.owner_id.encode()).hexdigest()
        self.tenant_id = _required(tenant_id, "tenant_id")
        self.subscription_id = _required(
            subscription_id,
            "subscription_id",
        )
        self.now = now or (lambda: datetime.now(UTC))

    def prepare(self) -> dict[str, Any]:
        moment = self.now()
        control = self._read_control()
        active = [
            row for row in control["drills"]
            if row["status"] in {"preparing", "aborting", "prepared", "cleaning"}
        ]
        if active:
            if len(active) != 1:
                raise RuntimeError("exactly one active fixture drill is required")
            if active[0]["status"] == "cleaning":
                raise RuntimeError("fixture cleanup is incomplete")
            if active[0]["status"] in {"preparing", "aborting"}:
                raise RuntimeError("fixture preparation is incomplete")
            return self._renew_expired(control, active[0], moment)
        registry_connections, registry_revision, registry_snapshot = (
            self.registry.list_with_snapshot()
        )
        existing = [
            row
            for row in registry_connections
            if row.connection_id.casefold().startswith("ontology-fixture-")
            or any(
                key in row.metadata
                for key in ("fixture_role", "fixture_drill_hash", "fixture_owner_hash")
            )
        ]
        if existing:
            raise RuntimeError("fixture namespace must be empty")
        drill_id = uuid.uuid4().hex
        fence = int(control.get("last_fence") or 0) + 1
        prefix = f"ontology-fixture-{drill_id[:12]}"
        source_candidates = [
            row
            for row in self.source_registry.list(include_disabled=False)
            if self.source_registry.metadata_for(row).environment
            in {"development", "test", "validation"}
            and row.metadata.get("ontology_discovery_enabled") is True
            and row.credential is not None
            and row.credential.active is True
        ]
        if len(source_candidates) != 1:
            raise RuntimeError(
                "exactly one eligible non-production source connection is required"
            )
        source_connection = source_candidates[0]
        if self.state.active_or_latest_epoch() is not None:
            raise RuntimeError("fixture scheduler epoch namespace must be empty")
        connection_ids = [f"{prefix}-{role}" for role in _FIXTURE_ROLES]
        source_connection_hash = _hash_json(source_connection.connection_id)
        fixture_connections = []
        for index, (connection_id, role) in enumerate(
            zip(connection_ids, _FIXTURE_ROLES, strict=True), start=1
        ):
            metadata = {
                "environment": "validation",
                "ontology_discovery_enabled": True,
                "fixture_drill_hash": hashlib.sha256(
                    drill_id.encode()
                ).hexdigest(),
                "fixture_role": role,
                "fixture_owner_hash": self.owner_hash,
                "fixture_fence": fence,
            }
            if index == 1:
                source_payload = source_connection.to_dict()
                source_payload.update(
                    {
                        "connection_id": connection_id,
                        "name": "Ontology validation source fixture",
                        "metadata": {
                            **source_connection.metadata,
                            **metadata,
                            "source_connection_hash": source_connection_hash,
                        },
                    }
                )
                fixture_connection = SubscriptionConnection.from_mapping(source_payload)
                if fixture_connection is None:
                    raise RuntimeError("source fixture connection is unavailable")
            else:
                fixture_connection = SubscriptionConnection(
                    connection_id=connection_id,
                    name=f"Ontology validation fixture {index}",
                    tenant_id=self.tenant_id,
                    subscription_id=str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            f"{drill_id}:subscription:{index}",
                        )
                    ),
                    credential=CredentialReference(
                        credential_id=f"{connection_id}-managed-identity",
                        kind="managed_identity",
                        client_id=self.owner_id,
                        tenant_id=self.tenant_id,
                    ),
                    metadata=metadata,
                )
            fixture_connections.append(fixture_connection)
        revision = registry_revision + 1
        registry_hash = _hash_json(connection_ids)
        expected_epoch = self.state.build_eligible_epoch(
            member_ids=connection_ids,
            registry_revision=revision,
            registry_hash=registry_hash,
            now=moment,
        )
        record = {
            "drill_id": drill_id,
            "drill_hash": hashlib.sha256(drill_id.encode()).hexdigest(),
            "owner_hash": self.owner_hash,
            "fence": fence,
            "status": "preparing",
            "connection_ids": connection_ids,
            "connection_set_hash": registry_hash,
            "source_connection_hash": source_connection_hash,
            "source_mirror_mode": FIXTURE_SOURCE_MIRROR_MODE,
            "epoch_id": expected_epoch["epoch_id"],
            "prepared_at": moment.isoformat(),
            "expires_at": (moment + timedelta(hours=2)).isoformat(),
            "template_hash": _hash_json(
                {
                    "roles": _FIXTURE_ROLES,
                    "count": 3,
                    "version": 2,
                    "source_mirror_mode": FIXTURE_SOURCE_MIRROR_MODE,
                }
            ),
            "prepare_intent": {
                "registry_revision": registry_revision,
                "connection_hashes": [
                    _hash_json(serialize_registry_connection(connection))
                    for connection in fixture_connections
                ],
                "epoch_hash": _hash_json(expected_epoch),
            },
            "receipts": [],
        }
        control["drills"].append(record)
        control["last_fence"] = fence
        self._write_control(control)
        self.registry.add_many(
            fixture_connections,
            expected_revision=registry_revision,
            expected_snapshot=registry_snapshot,
        )
        epoch = self.state.ensure_eligible_epoch(
            member_ids=connection_ids,
            registry_revision=revision,
            registry_hash=registry_hash,
            now=moment,
        )
        if epoch != expected_epoch:
            raise RuntimeError(
                "fixture scheduler epoch changed before control commit; "
                "fixture registry requires review"
            )
        present, current_revision, connection_hashes, _ = (
            self._fixture_connection_snapshot(record, connection_ids)
        )
        if (
            not present
            or current_revision != revision
            or connection_hashes != record["prepare_intent"]["connection_hashes"]
        ):
            raise RuntimeError(
                "fixture registry changed before control commit; "
                "fixture registry requires review"
            )
        if self.state.inspect_fixture_epoch(
            expected_epoch["epoch_id"], expected_member_ids=connection_ids
        ) != expected_epoch:
            raise RuntimeError(
                "fixture scheduler epoch changed before control commit; "
                "fixture registry requires review"
            )
        record["status"] = "prepared"
        record["receipts"].append({"event": "prepared", "at": moment.isoformat()})
        self._write_control(control)
        return copy.deepcopy(record)

    def _validate_preparation_intent(
        self, control: dict[str, Any], record: dict[str, Any]
    ) -> tuple[list[str], list[str], dict[str, Any]]:
        connection_ids = self._validate_fixture_identity(control, record)
        intent = record.get("prepare_intent")
        if not isinstance(intent, Mapping):
            raise TypeError("fixture preparation intent changed")
        revision = intent.get("registry_revision")
        hashes = intent.get("connection_hashes")
        if (
            type(revision) is not int
            or revision < 0
            or not isinstance(hashes, list)
            or len(hashes) != len(connection_ids)
            or any(not _fixture_digest(value) for value in hashes)
            or not _fixture_digest(intent.get("epoch_hash"))
            or record.get("receipts") != []
        ):
            raise RuntimeError("fixture preparation intent changed")
        try:
            prepared_at = datetime.fromisoformat(record["prepared_at"])
            expires_at = datetime.fromisoformat(record["expires_at"])
            if (
                prepared_at.tzinfo is None
                or prepared_at.utcoffset() is None
                or expires_at != prepared_at + timedelta(hours=2)
            ):
                raise ValueError("fixture preparation timestamps changed")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise RuntimeError("fixture preparation intent changed") from exc
        expected_epoch = self.state.build_eligible_epoch(
            member_ids=connection_ids,
            registry_revision=revision + 1,
            registry_hash=_hash_json(connection_ids),
            now=prepared_at,
        )
        if (
            record["epoch_id"] != expected_epoch["epoch_id"]
            or intent["epoch_hash"] != _hash_json(expected_epoch)
        ):
            raise RuntimeError("fixture preparation intent changed")
        return connection_ids, hashes, expected_epoch

    def _renew_expired(
        self, control: dict[str, Any], record: dict[str, Any], moment: datetime
    ) -> dict[str, Any]:
        expires_at = datetime.fromisoformat(str(record.get("expires_at") or ""))
        if expires_at.tzinfo is None:
            raise RuntimeError("fixture expiry must include a timezone")
        if expires_at > moment:
            raise RuntimeError("exactly zero active fixture drills are required")
        if record.get("template_hash") == _legacy_fixture_template_hash():
            raise RuntimeError("legacy fixture requires cleanup before preparation")
        connection_ids = self._validate_fixture_identity(control, record)
        if any(self.state.fixture_connection_retired(value) for value in connection_ids):
            raise RuntimeError("fixture retirement is in progress")
        self._validate_fixture_record(control, record)
        previous_expiry = expires_at.isoformat()
        record["expires_at"] = (moment + timedelta(hours=2)).isoformat()
        record.setdefault("receipts", []).append(
            {
                "event": "renewed",
                "at": moment.isoformat(),
                "previous_expires_at": previous_expiry,
                "expires_at": record["expires_at"],
            }
        )
        self._write_control(control)
        return copy.deepcopy(record)

    def _validate_fixture_record(
        self, control: dict[str, Any], record: dict[str, Any]
    ) -> tuple[int, list[str], str, RegistrySnapshot]:
        connection_ids = self._validate_fixture_identity(control, record)
        present, registry_revision, connection_hashes, registry_snapshot = (
            self._fixture_connection_snapshot(record, connection_ids)
        )
        if not present:
            raise PermissionError("fixture connection is unavailable")
        epoch = self.state.inspect_fixture_epoch(
            record["epoch_id"], expected_member_ids=connection_ids
        )
        if epoch is None:
            raise RuntimeError("fixture scheduler epoch changed")
        return registry_revision, connection_hashes, _hash_json(epoch), registry_snapshot

    def _validate_fixture_identity(
        self, control: dict[str, Any], record: dict[str, Any]
    ) -> list[str]:
        if record.get("owner_hash") != self.owner_hash:
            raise PermissionError("fixture owner changed")
        fence = record.get("fence")
        if type(fence) is not int or fence < 1 or fence != control.get("last_fence"):
            raise RuntimeError("fixture fence changed")
        connection_ids = record.get("connection_ids")
        if (
            not isinstance(connection_ids, list)
            or len(connection_ids) != len(_FIXTURE_ROLES)
            or any(
                not isinstance(value, str) or not value or value != value.strip()
                for value in connection_ids
            )
            or len({value.casefold() for value in connection_ids}) != len(_FIXTURE_ROLES)
        ):
            raise RuntimeError("fixture connection membership changed")
        if record.get("connection_set_hash") != _hash_json(connection_ids):
            raise RuntimeError("fixture connection set hash changed")
        legacy = record.get("template_hash") == _legacy_fixture_template_hash()
        if not legacy and record.get("template_hash") != _hash_json(
            {
                "roles": _FIXTURE_ROLES,
                "count": len(_FIXTURE_ROLES),
                "version": 2,
                "source_mirror_mode": FIXTURE_SOURCE_MIRROR_MODE,
            }
        ):
            raise RuntimeError("fixture template binding changed")
        if legacy:
            if any(
                name in record
                for name in ("source_mirror_mode", "source_connection_hash")
            ):
                raise RuntimeError("legacy fixture template binding changed")
        else:
            if record.get("source_mirror_mode") != FIXTURE_SOURCE_MIRROR_MODE:
                raise RuntimeError("fixture source mirror mode changed")
            if not _fixture_digest(record.get("source_connection_hash")):
                raise RuntimeError("fixture source lineage changed")
        drill_id = record.get("drill_id")
        if (
            not isinstance(drill_id, str)
            or not drill_id
            or record.get("drill_hash") != hashlib.sha256(drill_id.encode()).hexdigest()
        ):
            raise RuntimeError("fixture drill identity changed")
        if not is_canonical_fixture_identity(drill_id, connection_ids):
            label = "legacy fixture" if legacy else "fixture"
            raise RuntimeError(f"{label} generated identity changed")
        epoch_id = record.get("epoch_id")
        if not isinstance(epoch_id, str) or not epoch_id or epoch_id != epoch_id.strip():
            raise RuntimeError("fixture scheduler epoch changed")
        return connection_ids

    def _fixture_connection_snapshot(
        self, record: dict[str, Any], connection_ids: list[str]
    ) -> tuple[bool, int, list[str], RegistrySnapshot]:
        fixture_ids = {value.casefold() for value in connection_ids}
        connections: dict[str, SubscriptionConnection] = {}
        registry_connections, registry_revision, registry_snapshot = (
            self.registry.list_with_snapshot()
        )
        for row in registry_connections:
            connection_id = row.connection_id.casefold()
            if connection_id not in fixture_ids:
                if row.metadata.get("fixture_drill_hash") == record.get("drill_hash"):
                    raise RuntimeError("fixture connection membership changed")
                continue
            if connection_id in connections:
                raise RuntimeError("fixture connection identity is ambiguous")
            connections[connection_id] = row
        if not connections:
            return False, registry_revision, [], registry_snapshot
        if len(connections) != len(connection_ids):
            raise RuntimeError("partial fixture connection set")
        connection_hashes = []
        legacy = record.get("template_hash") == _legacy_fixture_template_hash()
        for index, (connection_id, expected_role) in enumerate(
            zip(connection_ids, _FIXTURE_ROLES, strict=True), start=1
        ):
            connection = connections.get(connection_id.casefold())
            if connection is None or not connection.is_active:
                raise PermissionError("fixture connection is unavailable")
            metadata = connection.metadata
            if (
                metadata.get("fixture_drill_hash") != record.get("drill_hash")
                or metadata.get("fixture_owner_hash") != self.owner_hash
                or type(metadata.get("fixture_fence")) is not int
                or metadata.get("fixture_fence") != record["fence"]
                or metadata.get("fixture_role") != expected_role
                or str(metadata.get("environment") or "").casefold() != "validation"
            ):
                raise PermissionError("fixture connection ownership changed")
            if legacy:
                if any(
                    name in metadata
                    for name in ("source_mirror_mode", "source_connection_hash")
                ):
                    raise RuntimeError("fixture source lineage changed")
                expected_subscription = (
                    self.subscription_id
                    if index == 1
                    else str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            f"{record['drill_id']}:subscription:{index}",
                        )
                    )
                )
                if (
                    connection.connection_id != connection_id
                    or connection.name != f"Ontology validation fixture {index}"
                    or connection.tenant_id != self.tenant_id
                    or connection.subscription_id != expected_subscription
                    or connection.credential
                    != CredentialReference(
                        credential_id=f"{connection_id}-managed-identity",
                        kind="managed_identity",
                        client_id=self.owner_id,
                        tenant_id=self.tenant_id,
                    )
                    or metadata.get("ontology_discovery_enabled") is not True
                ):
                    raise PermissionError("legacy fixture connection binding changed")
            elif expected_role == _FIXTURE_ROLES[0] and (
                metadata.get("source_connection_hash")
                != record.get("source_connection_hash")
            ):
                raise RuntimeError("fixture source lineage changed")
            connection_hashes.append(_hash_json(connection.to_dict()))
        return True, registry_revision, connection_hashes, registry_snapshot

    def cleanup(self) -> dict[str, Any]:
        return self._cleanup(expired_only=False)

    def sweep_expired(self) -> dict[str, int]:
        control = self._read_control()
        moment = self.now()
        expired = [
            row
            for row in control["drills"]
            if row["status"] in {"preparing", "aborting", "prepared", "cleaning"}
            and datetime.fromisoformat(row["expires_at"]) <= moment
        ]
        swept = 0
        for _row in expired:
            self._cleanup(expired_only=True)
            swept += 1
        return {"swept": swept}

    def _cleanup(self, *, expired_only: bool) -> dict[str, Any]:
        moment = self.now()
        control = self._read_control()
        active = [
            row for row in control["drills"]
            if row["status"] in {"preparing", "aborting", "prepared", "cleaning"}
        ]
        if len(active) != 1:
            raise RuntimeError("exactly one active fixture drill is required")
        record = active[0]
        expired = datetime.fromisoformat(record["expires_at"]) <= moment
        if expired_only and not expired:
            raise RuntimeError("active fixture drill has not expired")
        if record["status"] in {"preparing", "aborting"}:
            return self._abort_preparation(control, record, moment)
        if any(
            not isinstance(connection_id, str)
            or not connection_id.casefold().startswith("ontology-fixture-")
            for connection_id in record["connection_ids"]
        ):
            raise PermissionError("fixture cleanup cannot delete non-fixture connections")
        legacy = record.get("template_hash") == _legacy_fixture_template_hash()
        intent_fields = (
            "drill_hash", "owner_hash", "fence", "connection_set_hash", "epoch_id",
        )
        intent_fields += (
            ("template_hash",)
            if legacy
            else ("source_connection_hash", "source_mirror_mode")
        )
        recovering = record["status"] == "cleaning"
        if not recovering:
            registry_revision, connection_hashes, epoch_hash, registry_snapshot = (
                self._validate_fixture_record(control, record)
            )
            record["cleanup_intent"] = {name: record[name] for name in intent_fields}
            record["cleanup_intent"]["connection_hashes"] = connection_hashes
            record["cleanup_intent"]["epoch_hash"] = epoch_hash
            record["status"] = "cleaning"
            connections_present = True
            connection_ids = record["connection_ids"]
        else:
            connection_ids = self._validate_fixture_identity(control, record)
            intent = record.get("cleanup_intent")
            if (
                not isinstance(intent, Mapping)
                or any(intent.get(name) != record[name] for name in intent_fields)
                or type(intent.get("fence")) is not int
                or (
                    legacy
                    and any(
                        name in intent
                        for name in ("source_connection_hash", "source_mirror_mode")
                    )
                )
            ):
                raise RuntimeError("fixture cleanup intent changed")
            hashes = intent.get("connection_hashes")
            epoch_hash = intent.get("epoch_hash")
            if (
                not isinstance(hashes, list)
                or len(hashes) != len(connection_ids)
                or any(not _fixture_digest(value) for value in hashes)
                or not _fixture_digest(epoch_hash)
            ):
                raise RuntimeError("fixture cleanup intent changed")
            (
                connections_present,
                registry_revision,
                current_hashes,
                registry_snapshot,
            ) = self._fixture_connection_snapshot(record, connection_ids)
            if connections_present and current_hashes != hashes:
                raise RuntimeError("fixture connection content changed")
        epoch = self._cleanup_epoch_snapshot(record, connection_ids)
        if connections_present and epoch is None:
            raise RuntimeError("fixture scheduler epoch is unavailable")
        fence_created = self.state.fence_fixture_retirement(
            drill_id=record["drill_id"],
            owner_hash=record["owner_hash"],
            fence=record["fence"],
            connection_ids=connection_ids,
            connection_hashes=record["cleanup_intent"]["connection_hashes"],
            epoch_id=record["epoch_id"],
            epoch_hash=record["cleanup_intent"]["epoch_hash"],
            expected_epoch=epoch,
            allow_missing_epoch=recovering and not connections_present,
            now=moment,
        )
        resumed = recovering or not fence_created
        if not recovering:
            self._write_control(control)
        self._confirm_cleanup_control(control)
        if connections_present:
            deleted = self.registry.delete_many(
                connection_ids,
                expected_revision=registry_revision,
                expected_snapshot=registry_snapshot,
            )
            if (
                len(deleted) != len(connection_ids)
                or {row.connection_id.casefold() for row in deleted}
                != {value.casefold() for value in connection_ids}
            ):
                raise RuntimeError("fixture registry deletion receipt changed")
        remaining_connections, _, _, _ = self._fixture_connection_snapshot(
            record, connection_ids
        )
        if remaining_connections:
            raise RuntimeError("fixture registry is not empty after cleanup")
        self._confirm_cleanup_control(control)
        epoch = self._cleanup_epoch_snapshot(record, connection_ids)
        if epoch is None and not recovering:
            raise RuntimeError("fixture scheduler epoch disappeared during cleanup")
        if epoch is not None:
            self.state.remove_fixture_epoch(
                record["epoch_id"],
                expected_member_ids=connection_ids,
                expected_epoch=epoch,
                now=moment,
            )
        if self.state.inspect_fixture_epoch(
            record["epoch_id"], expected_member_ids=connection_ids
        ) is not None:
            raise RuntimeError("fixture scheduler epoch is not empty after cleanup")
        if resumed or legacy:
            record["status"] = "recovered"
        elif expired_only:
            record["status"] = "swept"
        else:
            record["status"] = "cleaned"
        record["receipts"].append(
            {"event": record["status"], "at": moment.isoformat()}
        )
        self._write_control(control)
        return copy.deepcopy(record)

    def _abort_preparation(
        self, control: _FixtureControl, record: dict[str, Any], moment: datetime
    ) -> dict[str, Any]:
        connection_ids, hashes, expected_epoch = self._validate_preparation_intent(
            control, record
        )
        if record["status"] == "preparing":
            record["status"] = "aborting"
            self._write_control(control)
        epoch = self.state.inspect_fixture_epoch(
            record["epoch_id"], expected_member_ids=connection_ids
        )
        if epoch is not None and epoch != expected_epoch:
            raise RuntimeError("fixture preparation epoch changed")
        present, registry_revision, current_hashes, registry_snapshot = (
            self._fixture_connection_snapshot(record, connection_ids)
        )
        if present and current_hashes != hashes:
            raise RuntimeError("fixture preparation connection content changed")
        self.state.fence_fixture_retirement(
            drill_id=record["drill_id"],
            owner_hash=record["owner_hash"],
            fence=record["fence"],
            connection_ids=connection_ids,
            connection_hashes=hashes,
            epoch_id=record["epoch_id"],
            epoch_hash=record["prepare_intent"]["epoch_hash"],
            expected_epoch=epoch,
            allow_missing_epoch=epoch is None,
            require_no_runs=True,
            now=moment,
        )
        self._confirm_cleanup_control(control)
        if present:
            deleted = self.registry.delete_many(
                connection_ids,
                expected_revision=registry_revision,
                expected_snapshot=registry_snapshot,
            )
            if [row.connection_id for row in deleted] != connection_ids:
                raise RuntimeError("fixture registry deletion receipt changed")
        else:
            self.registry.advance_revision(
                expected_revision=registry_revision,
                expected_snapshot=registry_snapshot,
            )
        if self._fixture_connection_snapshot(record, connection_ids)[0]:
            raise RuntimeError("fixture registry is not empty after cleanup")
        self._confirm_cleanup_control(control)
        current_epoch = self.state.inspect_fixture_epoch(
            record["epoch_id"], expected_member_ids=connection_ids
        )
        if current_epoch is not None:
            if current_epoch != expected_epoch:
                raise RuntimeError("fixture preparation epoch changed")
            self.state.remove_fixture_epoch(
                record["epoch_id"],
                expected_member_ids=connection_ids,
                expected_epoch=expected_epoch,
                now=moment,
            )
        if self.state.inspect_fixture_epoch(
            record["epoch_id"], expected_member_ids=connection_ids
        ) is not None:
            raise RuntimeError("fixture scheduler epoch is not empty after cleanup")
        record["status"] = "recovered"
        record["receipts"].append({"event": "recovered", "at": moment.isoformat()})
        self._write_control(control)
        return copy.deepcopy(record)

    def _confirm_cleanup_control(self, expected: dict[str, Any]) -> None:
        if self._read_control() != expected:
            raise RuntimeError("fixture cleanup control changed")

    def _cleanup_epoch_snapshot(
        self, record: dict[str, Any], connection_ids: list[str]
    ) -> dict[str, Any] | None:
        epoch = self.state.inspect_fixture_epoch(
            record["epoch_id"], expected_member_ids=connection_ids
        )
        if epoch is not None and _hash_json(epoch) != record["cleanup_intent"]["epoch_hash"]:
            raise RuntimeError("fixture scheduler epoch changed")
        return epoch

    def _read_control(self) -> _FixtureControl:
        try:
            snapshot = self.documents.read_snapshot(_FIXTURE_DOCUMENT)
        except DocumentConflictError as exc:
            raise RuntimeError("fixture control changed") from exc
        return _FixtureControl(self._checked_control(snapshot.payload), etag=snapshot.etag)

    @staticmethod
    def _checked_control(payload: Mapping[str, Any]) -> dict[str, Any]:
        drills = fixture_control_records(payload)
        if any(row["status"] not in FIXTURE_CONTROL_STATUSES for row in drills):
            raise ValueError("fixture control contains an unsupported status")
        return {
            "revision": payload.get("revision", 0),
            "last_fence": payload.get("last_fence", 0),
            "drills": copy.deepcopy(drills),
        }

    def _write_control(self, control: _FixtureControl) -> None:
        if not isinstance(control, _FixtureControl):
            raise TypeError("fixture control must be read before writing")
        payload = self._checked_control(control)
        expected = payload["revision"]
        if expected != control.persisted_revision:
            raise ValueError("fixture control revision cannot change before writing")
        if payload["last_fence"] < control.persisted_fence:
            raise ValueError("fixture control last_fence cannot decrease")
        payload["revision"] = expected + 1
        try:
            if control.etag is not None:
                written = self.documents.replace_if_match(
                    _FIXTURE_DOCUMENT, payload, expected_etag=control.etag
                )
            else:
                written = self.documents.create_only(_FIXTURE_DOCUMENT, payload)
        except DocumentConflictError as exc:
            raise RuntimeError("fixture control changed") from exc
        if not written.etag:
            raise RuntimeError("fixture control write returned no ETag")
        control["revision"] = payload["revision"]
        control.etag = written.etag
        control.persisted_revision = payload["revision"]
        control.persisted_fence = payload["last_fence"]


def _fixture_lifecycle_from_env(
    *, require_source_mirror: bool = False
) -> ValidationFixtureLifecycle:
    if require_source_mirror and (
        os.environ.get("AIOPS_ONTOLOGY_FIXTURE_SOURCE_MIRROR_MODE")
        != FIXTURE_SOURCE_MIRROR_MODE
    ):
        raise PermissionError("validation fixture source mirror mode is not approved")
    return ValidationFixtureLifecycle(
        connection_home=_required(
            os.environ.get("AIOPS_CONNECTION_HOME"), "AIOPS_CONNECTION_HOME"
        ),
        source_connection_home=_required(
            os.environ.get("AIOPS_SOURCE_CONNECTION_HOME"),
            "AIOPS_SOURCE_CONNECTION_HOME",
        ),
        fixture_home=_required(
            os.environ.get("AIOPS_ONTOLOGY_FIXTURE_HOME"),
            "AIOPS_ONTOLOGY_FIXTURE_HOME",
        ),
        state_home=_required(
            os.environ.get("AIOPS_ONTOLOGY_STATE_HOME"),
            "AIOPS_ONTOLOGY_STATE_HOME",
        ),
        environment=_required(
            os.environ.get("AIOPS_ONTOLOGY_ENVIRONMENT"),
            "AIOPS_ONTOLOGY_ENVIRONMENT",
        ),
        owner_id=_required(os.environ.get("AZURE_CLIENT_ID"), "AZURE_CLIENT_ID"),
        tenant_id=_required(
            os.environ.get("AIOPS_ONTOLOGY_FIXTURE_TENANT_ID"),
            "AIOPS_ONTOLOGY_FIXTURE_TENANT_ID",
        ),
        subscription_id=_required(
            os.environ.get("AIOPS_ONTOLOGY_FIXTURE_SUBSCRIPTION_ID"),
            "AIOPS_ONTOLOGY_FIXTURE_SUBSCRIPTION_ID",
        ),
    )


def main(argv: list[str] | None = None) -> int:
    """Run one fixed validation fixture lifecycle command."""

    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command",
        choices=("fixture-prepare", "fixture-cleanup", "fixture-sweep"),
    )
    args = parser.parse_args(argv)
    lifecycle = _fixture_lifecycle_from_env(
        require_source_mirror=args.command == "fixture-prepare"
    )
    result = (
        lifecycle.prepare()
        if args.command == "fixture-prepare"
        else (
            lifecycle.cleanup()
            if args.command == "fixture-cleanup"
            else lifecycle.sweep_expired()
        )
    )
    print(
        json.dumps(
            {
                "status": result.get("status", "completed"),
                "count": len(result.get("connection_ids", [])),
                "swept": int(result.get("swept", 0)),
                "drill_hash": result.get("drill_hash", ""),
            },
            sort_keys=True,
        )
    )
    return 0


def build_production_runtime(
    *,
    environ: Mapping[str, str] | None = None,
    owner: str,
    curator: Curator | None = None,
    planner_selection: PlannerSelection | None = None,
    monitor_dependency_reader: Callable[
        [SubscriptionConnection], list[Mapping[str, Any]] | None
    ]
    | None = None,
    monitor_identity_bindings: Callable[
        [SubscriptionConnection], MonitorIdentityBindings | MonitorBindingMap
    ]
    | None = None,
) -> ProductionCoordinatorRuntime:
    """Build the existing graph, optionally borrowing a protocol-only curator.

    Injection does not relax environment/root validation or hard-shadow policy.
    The caller owns an injected curator and any external transport it uses.
    """

    config = ProductionRuntimeConfig.from_environ(environ)
    selection = planner_selection or select_planner(
        execution_class="live" if curator is None else "provenance_unavailable"
    )
    selection.require_supported()
    registry = ConnectionRegistry(config.connection_home)
    documents = OneLakeDocumentStore(config.state_home)
    run_store = OntologyRunStore(
        config.state_home,
        document_store=documents,
    )
    commands = CoordinatorCommandConsumer(config.command_home)
    dispatch = PublisherDispatchStore(config.dispatch_home).coordinator()
    connector_env = dict(os.environ if environ is None else environ)
    if config.source_home:
        connector_env["AIOPS_CONNECTOR_OUTPUT_DIR"] = config.source_home
    connector_config = ConnectorConfig.load(config.connector_config_path, env=connector_env)
    owned_curator = (
        OntologyCurator(
            project_endpoint=config.foundry_endpoint,
            agent_name=config.agent_name,
            agent_version=config.agent_version,
        )
        if curator is None else None
    )
    selected_curator = curator if curator is not None else owned_curator
    assert selected_curator is not None
    # Default-off, server-selected.  A selected maintenance mode without the
    # approved ledger binding fails startup closed; no caller/model flag exists.
    maintenance_reader = build_production_reader(environ if environ is not None else os.environ)
    maintenance = None
    ledger = None
    budget_ledger = None
    pricing = None
    max_cost_usd = None
    max_total_seconds = 1800.0
    input_overhead_tokens = None
    if maintenance_reader is not None:
        # Production cannot qualify an arbitrary protocol implementation (or a
        # subclass overriding the bounded attempt seam) by a caller boolean.
        if type(selected_curator) is not OntologyCurator:
            raise MaintenanceConfigError("maintenance_budget_unqualified")
        ledger_path = str(
            (environ if environ is not None else os.environ).get(
                "ONTOLOGY_MAINTENANCE_LEDGER_PATH"
            )
            or ""
        ).strip()
        if not ledger_path:
            raise MaintenanceConfigError("maintenance_first_admission_ledger_required")
        maintenance = MaintenanceAdmission(reader=maintenance_reader)
        ledger = FirstAdmissionLedger(ledger_path)
        bindings = environ if environ is not None else os.environ
        try:
            budget_path = str(bindings.get("ONTOLOGY_MAINTENANCE_BUDGET_PATH") or "").strip()
            pricing = json.loads(str(bindings.get("ONTOLOGY_MAINTENANCE_PRICING_JSON") or "null"))
            max_cost_usd = float(bindings.get("ONTOLOGY_MAINTENANCE_MAX_COST_USD") or "nan")
            max_total_seconds = float(bindings.get("ONTOLOGY_MAINTENANCE_MAX_SECONDS") or "1800")
            input_overhead_tokens = int(bindings.get("ONTOLOGY_MAINTENANCE_INPUT_OVERHEAD_TOKENS") or "")
            if not budget_path or not isinstance(pricing, Mapping):
                raise ValueError
            budget_ledger = BudgetLedger(budget_path)
        except (TypeError, ValueError):
            raise MaintenanceConfigError("maintenance_budget_unqualified") from None
    processor = ProductionConnectionProcessor(
        store=run_store,
        dispatch=dispatch,
        connector_config=connector_config,
        curator=selected_curator,
        planner_selection=selection,
        monitor_dependency_reader=monitor_dependency_reader,
        monitor_identity_bindings=monitor_identity_bindings,
        maintenance=maintenance,
        first_admission_ledger=ledger,
        budget_ledger=budget_ledger,
        pricing=pricing,
        max_cost_usd=max_cost_usd,
        max_total_seconds=max_total_seconds,
        input_overhead_tokens=input_overhead_tokens,
    )
    source_generation = _source_generation
    intake = CoordinatorIntakeAdapter(
        registry=registry,
        commands=commands,
        run_store=run_store,
        source_generation=source_generation,
        environment=config.runtime_mode,
        owner=f"{owner}:intake",
    )
    scheduler = EligibleConnectionScheduler(
        registry=registry,
        run_store=run_store,
        processor=processor,
        source_generation=source_generation,
        owner=owner,
        environment=config.runtime_mode,
    )
    return ProductionCoordinatorRuntime(
        config=config,
        registry=registry,
        run_store=run_store,
        intake=intake,
        scheduler=scheduler,
        processor=processor,
        owned_curator=owned_curator,
    )


def _processing_failure_diagnostic(exc: Exception) -> dict[str, int | str | None]:
    import base64
    import binascii
    from urllib.parse import unquote, urlsplit

    stage = "processing"
    storage_component = "state"
    storage_root = ""
    document_name = ""
    source_module = "unknown"
    exception_module = type(exc).__module__

    def safe_module_name(module: object) -> str:
        if (
            isinstance(module, str)
            and len(module) <= 128
            and all(part.isidentifier() for part in module.split("."))
        ):
            return module
        return "other"

    exception_module = safe_module_name(exception_module)
    stages = {
        "onboarding.credentials": "credential_resolution",
        "ontology_discovery.curator": "curation",
        "intelligence.inventory.pipeline": "inventory_refresh",
        "onboarding.ingestion_service": "inventory_refresh",
    }
    storage_components = {
        "ontology_discovery.store": "coordinator",
        "ontology_discovery.dispatch_store": "dispatch",
        "intelligence.inventory.pipeline": "inventory",
        "onboarding.ingestion_service": "inventory",
    }
    storage_operations = {
        "_read_locked": "read",
        "read_snapshot": "read",
        "write": "write",
        "create_only": "create",
        "_create_remote_bytes": "create",
    }
    traceback = exc.__traceback__
    while traceback is not None:
        module = traceback.tb_frame.f_globals.get("__name__")
        storage_component = storage_components.get(module, storage_component)
        stage = stages.get(module, stage)
        safe_module = safe_module_name(module)
        if safe_module.split(".", 1)[0] in {
            "intelligence",
            "onboarding",
            "ontology_discovery",
            "storage",
        }:
            source_module = safe_module
        if module == "storage.onelake_documents":
            documents = traceback.tb_frame.f_locals.get("self")
            storage_root = getattr(documents, "root", storage_root)
            document_name = traceback.tb_frame.f_locals.get("name", document_name)
            operation = storage_operations.get(
                traceback.tb_frame.f_code.co_name, "storage"
            )
            stage = f"{storage_component}_{operation}"
        traceback = traceback.tb_next
    response = getattr(exc, "response", None)
    request = getattr(response, "request", None)
    if storage_root and document_name and request is not None:
        root = urlsplit(storage_root)
        target = urlsplit(str(getattr(request, "url", "")))
        workspace = root.netloc.partition("@")[0]
        expected_path = f"/{workspace}/{root.path.strip('/')}/{document_name}"
        headers = getattr(request, "headers", {})
        authorization = str(headers.get("Authorization", ""))
        claims = {}
        if authorization.startswith("Bearer "):
            parts = authorization.removeprefix("Bearer ").split(".")
            if len(parts) == 3:
                try:
                    decoded = json.loads(
                        base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
                    )
                except (ValueError, UnicodeDecodeError, binascii.Error):
                    decoded = {}
                if isinstance(decoded, dict):
                    claims = decoded
        expected_client = os.environ.get("AZURE_CLIENT_ID", "")
        actual_client = claims.get("appid") or claims.get("azp")
        logger.warning(
            "ontology_storage_authority root_match=%s target_match=%s "
            "client_match=%s storage_audience=%s token_present=%s",
            storage_root == os.environ.get("AIOPS_ONTOLOGY_DISPATCH_HOME")
            if storage_component == "dispatch" else None,
            unquote(target.path) == expected_path
            and target.hostname in {
                "onelake.dfs.fabric.microsoft.com",
                "onelake.blob.fabric.microsoft.com",
                "australiaeast-onelake.dfs.fabric.microsoft.com",
                "australiaeast-onelake.blob.fabric.microsoft.com",
            },
            bool(expected_client) and actual_client == expected_client,
            claims.get("aud") in {
                "https://storage.azure.com", "https://storage.azure.com/"
            },
            bool(claims),
        )
    status = getattr(exc, "status_code", None)
    if type(status) is not int or not 100 <= status <= 599:
        status = None
    error = getattr(exc, "error", None)
    code = getattr(error, "code", None) or getattr(exc, "error_code", None)
    inner = getattr(error, "innererror", None)
    if isinstance(inner, Mapping):
        code = inner.get("code") or code
    allowed_codes = {
        "Forbidden",
        "ForbiddenByRbac",
        "ForbiddenByFirewall",
        "ForbiddenByConnection",
        "Unauthorized",
        "SecretNotFound",
        "AccessDenied",
        "AuthenticationFailed",
        "CapacityNotActive",
        "NotFound",
        "AuthorizationPermissionMismatch",
        "AuthorizationFailure",
        "PathNotFound",
        "BlobNotFound",
        "FilesystemNotFound",
        "DirectoryNotFound",
    }
    return {
        "stage": stage,
        "http_status": status,
        "provider_code": code
        if isinstance(code, str) and code in allowed_codes
        else "other",
        "exception_module": exception_module,
        "source_module": source_module,
    }


def _source_generation(connection: SubscriptionConnection) -> str:
    if connection.sync_state and connection.sync_state.last_successful_sync_at:
        # source_version is the query version, not an inventory snapshot ID.
        successful_snapshot = {
            "connection_id": connection.connection_id,
            "last_successful_sync_at": connection.sync_state.last_successful_sync_at,
        }
        return "source-" + _hash_json(successful_snapshot)[:24]
    source_version = (
        connection.sync_state.source_version if connection.sync_state else None
    )
    if source_version:
        return source_version
    return "source-" + _hash_json(connection.to_dict())[:24]


def _authorization_audit(
    command: Mapping[str, Any], *, outcome: str, reason_code: str
) -> dict[str, Any]:
    return {
        "command_hash": hashlib.sha256(
            str(command["command_id"]).encode()
        ).hexdigest(),
        "actor_hash": command["actor_hash"],
        "scope_hash": command["effective_scope_hash"],
        "action": command["action"],
        "outcome": outcome,
        "reason_code": reason_code,
    }


def _preserve_bounded_cost_rows(
    *,
    previous_graph: Mapping[str, Any],
    entities: list[dict[str, Any]],
    relationships: list[dict[str, Any]],
    coverage: Mapping[str, str],
    tenant_id: str,
    subscription_id: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Keep cost rows outside the observed window and their surviving edges."""
    current_entities = list(entities)
    current_relationships = list(relationships)
    entity_ids = {
        str(row.get("resource_id") or "").strip().casefold()
        for row in current_entities
    }
    retained: set[str] = set()
    start = date.fromisoformat(coverage["cost_window_start"])
    end = date.fromisoformat(coverage["cost_window_end"])
    for row in previous_graph["entities"]:
        if str(row.get("entity_type") or "").casefold() != "costactual":
            continue
        resource_id = str(row.get("resource_id") or "").strip().casefold()
        if resource_id in entity_ids:
            continue
        if (
            not resource_id
            or str(row.get("tenant_id") or "").strip().casefold() != tenant_id.casefold()
            or str(row.get("subscription_id") or "").strip().casefold()
            != subscription_id.casefold()
        ):
            raise InventoryCoverageError("previous_cost_row_scope_unproved")
        if coverage["cost_status"] != "disabled":
            try:
                payload = json.loads(row.get("payload_json", ""))
                if not isinstance(payload, dict):
                    raise TypeError
                usage_date = date.fromisoformat(str(payload.get("usageDate") or ""))
            except (TypeError, ValueError):
                raise InventoryCoverageError("previous_cost_row_window_unproved") from None
            if start <= usage_date <= end:
                continue
        current_entities.append(copy.deepcopy(row))
        entity_ids.add(resource_id)
        retained.add(resource_id)

    relationship_ids = {
        str(row.get("resource_id") or "").strip().casefold()
        for row in current_relationships
    }
    triples = {
        (
            str(row.get("subject_id") or "").strip().casefold(),
            str(row.get("predicate") or ""),
            str(row.get("object_id") or "").strip().casefold(),
        )
        for row in current_relationships
    }
    for row in previous_graph["relationships"]:
        subject = str(row.get("subject_id") or "").strip().casefold()
        target = str(row.get("object_id") or "").strip().casefold()
        resource_id = str(row.get("resource_id") or "").strip().casefold()
        triple = (subject, str(row.get("predicate") or ""), target)
        if (
            (subject in retained or target in retained)
            and subject in entity_ids
            and target in entity_ids
            and resource_id not in relationship_ids
            and triple not in triples
            and not MaintenanceAuthorizer.model_rows([row])
        ):
            current_relationships.append(copy.deepcopy(row))
            relationship_ids.add(resource_id)
            triples.add(triple)
    return current_entities, current_relationships


def _bound_baseline_dispatch(
    dispatches: CoordinatorDispatchView,
    baseline: Mapping[str, Any],
    connection_id: str,
) -> dict[str, Any]:
    dispatch_id = baseline.get("dispatch_id")
    content_hash = baseline.get("dispatch_content_hash")
    run_id = baseline.get("run_id")
    if not all(isinstance(value, str) and value for value in (dispatch_id, content_hash, run_id)):
        raise InventoryCoverageError("baseline_dispatch_proof_missing_or_legacy")
    dispatch = dispatches.get_publish(dispatch_id)
    if (
        dispatch is None
        or dispatch.get("reconciliation_gated") is not True
        or dispatch.get("content_hash") != content_hash
        or dispatch.get("run_id") != run_id
        or dispatch.get("connection_id") != connection_id.casefold()
        or dispatch.get("source_generation_id") != baseline.get("committed_watermark")
        or dispatch.get("status")
        not in {"staged", "pending", "retrying", "claimed", "succeeded", "failed"}
    ):
        raise InventoryCoverageError("baseline_dispatch_binding_conflict")
    immutable = {
        key: dispatch.get(key)
        for key in ("type", "run_id", "connection_id", "source_generation_id", "candidate")
    }
    candidate = dispatch.get("candidate")
    graph = baseline["graph"]
    if (
        _hash_json(immutable) != content_hash
        or not isinstance(candidate, Mapping)
        or not isinstance(candidate.get("entities"), list)
        or not isinstance(candidate.get("relationships"), list)
        or normalize_graph_state(
            entities=candidate["entities"],
            relationships=candidate["relationships"],
            pending_relationships=graph["pending"],
        ) != graph
    ):
        raise InventoryCoverageError("baseline_dispatch_binding_conflict")
    return dispatch


def _hash_json(value: object) -> str:
    canonical = json.dumps(
        value, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _bind_maintenance_entity_scope(
    row: dict[str, Any], *, connection: SubscriptionConnection
) -> dict[str, Any]:
    if "scope" in row:
        return row
    tenant = str(row.get("tenant_id") or "").strip().casefold()
    subscription = str(row.get("subscription_id") or "").strip().casefold()
    if (
        not tenant
        or not subscription
        or tenant != connection.tenant_id.strip().casefold()
        or subscription != connection.subscription_id.strip().casefold()
    ):
        return row
    return {**row, "scope": connection.scope_key.casefold()}


def _manifest_time(manifest: Mapping[str, Any], fallback: datetime) -> datetime:
    value = manifest.get("startedAt") or manifest.get("completedAt")
    if not value:
        return fallback
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return fallback
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return fallback
    return parsed


def _run_lease_matches(
    current: Mapping[str, Any] | None, claimed: Mapping[str, Any]
) -> bool:
    return bool(
        current is not None
        and current.get("status") == "running"
        and current.get("lease_owner") == claimed.get("lease_owner")
        and current.get("fencing_token") == claimed.get("fencing_token")
    )


def _merge_candidate_pairs(
    deterministic: list[Mapping[str, Any]],
    projected: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Keep one scoped record per exact directional triple."""

    by_pair: dict[tuple[str, str, str], dict[str, Any]] = {}
    for record in (*deterministic, *projected):
        key = (
            str(record.get("subject_id") or "").casefold(),
            str(record.get("predicate") or ""),
            str(record.get("object_id") or "").casefold(),
        )
        if not all(key):
            continue
        current = by_pair.get(key)
        if current is None or record.get("evidence_ids"):
            by_pair[key] = {**dict(record), "scope": str(record.get("scope") or "")}
    return [
        by_pair[key]
        for key in sorted(by_pair)
    ]


def _required(value: object, name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{name} must not be empty")
    return text


def _foundry_endpoint(value: object) -> str:
    endpoint = _required(value, "FOUNDRY_PROJECT_ENDPOINT").rstrip("/")
    parsed = urlparse(endpoint)
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "FOUNDRY_PROJECT_ENDPOINT must be an absolute credential-free HTTPS URL"
        )
    return endpoint


__all__ = [
    "CoordinatorIntakeAdapter",
    "EligibleConnectionScheduler",
    "ProductionConnectionProcessor",
    "ProductionCoordinatorRuntime",
    "ProductionRuntimeConfig",
    "ValidationFixtureLifecycle",
    "build_production_runtime",
    "main",
    "validate_capability_roots",
]


if __name__ == "__main__":
    raise SystemExit(main())
