"""Finite production entry point for the dedicated ontology publisher."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from fabric.auth import FabricAuthConfig
from fabric.config import FabricRuntimeConfig
from fabric.dataset_mapper import ONTOLOGY_RELATIONSHIP_TYPES
from fabric.runtime import build_runtime
from onboarding.paths import connection_dataset_root
from onboarding.registry import ConnectionRegistry
from ontology.ontology_validator import OntologyValidator
from storage.datasets import DatasetStore
from storage.locking import MonotonicFenceAllocator
from storage.onelake_documents import OneLakeDocumentStore
from storage.root_identity import (
    capability_roots_are_disjoint,
    capability_roots_overlap,
)

from .command_intake import PublisherCommandConsumer
from .dispatch_store import PublisherDispatchStore
from .drill_control import DrillControlConfig, PublisherDrillControl
from .local_publication import (
    LocalDeterministicMaterializer,
    LocalMaintenanceMaterializer,
)
from .maintenance_admission import vocabulary_fingerprint
from .maintenance_consumers import MaintenanceConsumerCheck
from .maintenance_materialization import (
    CandidateGenerationMaterializer,
    ProductConsumerPorts,
)
from .maintenance_release import MaintenanceConfigError, build_production_reader
from .publisher import OntologyGenerationPublisher, PublicationSafetyError
from .publisher_worker import PublisherIntakeAdapter, PublisherWorker
from .source_binding import source_root_digest, validate_source_home

PUBLISHER_CAPABILITIES = {
    "connection": frozenset({"read"}),
    "command": frozenset({"claim_rollback", "status"}),
    "state": frozenset(),
    "dispatch": frozenset(
        {"claim_publish", "claim_rollback", "status", "create_rollback"}
    ),
    "publication": frozenset({"read", "write", "stage", "pointer"}),
}


@dataclass(frozen=True)
class PublisherRuntimeConfig:
    roots: Mapping[str, str]
    fabric_config: str
    publisher_client_id: str
    runtime_mode: str
    capabilities: Mapping[str, frozenset[str]]
    drill_enabled: bool = False
    drill_root: str = ""
    environment: str = ""
    drill_connection_environment: str = ""
    drill_workspace_environment: str = ""
    validation_source_root: str = ""
    validation_connection_id: str = ""
    source_home: str = ""

    def source_root_for(self, connection_id: str) -> str:
        """Resolve the producer's exact connection-scoped ingestion root."""
        return connection_dataset_root(
            _required(self.source_home, "AIOPS_CONNECTOR_OUTPUT_DIR"), connection_id
        )

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None
    ) -> PublisherRuntimeConfig:
        values = env if env is not None else os.environ
        if values.get("AIOPS_IDENTITY_CLASS") != "publisher":
            raise ValueError("AIOPS_IDENTITY_CLASS must be publisher")
        publisher_id = _required(
            values.get("AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID"),
            "AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID",
        )
        if values.get("AZURE_CLIENT_ID") != publisher_id:
            raise ValueError(
                "AZURE_CLIENT_ID must equal AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID"
            )
        if str(values.get("AIOPS_ONTOLOGY_STATE_HOME") or "").strip():
            raise ValueError("publisher must not receive AIOPS_ONTOLOGY_STATE_HOME")
        roots = {
            name: _required(values.get(variable), variable)
            for name, variable in (
                ("connection", "AIOPS_CONNECTION_HOME"),
                ("command", "AIOPS_ONTOLOGY_COMMAND_HOME"),
                ("dispatch", "AIOPS_ONTOLOGY_DISPATCH_HOME"),
                ("publication", "AIOPS_ONTOLOGY_PUBLICATION_HOME"),
            )
        }
        _validate_publisher_capability_roots(roots)
        mode = str(values.get("AIOPS_RUNTIME_MODE") or "production").casefold()
        if mode == "production" and any(
            not value.startswith("abfss://") for value in roots.values()
        ):
            raise ValueError("production publisher roots must be OneLake URIs")
        drill_enabled = str(
            values.get("AIOPS_ONTOLOGY_DRILL_ENABLED") or ""
        ).casefold() in {"1", "true", "yes"}
        drill_root = str(values.get("AIOPS_ONTOLOGY_DRILL_HOME") or "").strip()
        source_protected_roots = list(roots.values())
        if drill_enabled and drill_root:
            source_protected_roots.append(drill_root)
        source_home = str(values.get("AIOPS_CONNECTOR_OUTPUT_DIR") or "").strip()
        if mode == "production" or source_home:
            source_home = validate_source_home(
                source_home,
                capability_roots=source_protected_roots,
                production=mode == "production",
            )
        return cls(
            roots=roots,
            fabric_config=_required(
                values.get("AIOPS_FABRIC_CONFIG"), "AIOPS_FABRIC_CONFIG"
            ),
            publisher_client_id=publisher_id,
            runtime_mode=mode,
            capabilities=PUBLISHER_CAPABILITIES,
            drill_enabled=drill_enabled,
            drill_root=drill_root,
            environment=str(values.get("AIOPS_ENVIRONMENT") or "").strip(),
            drill_connection_environment=str(
                values.get("AIOPS_DRILL_CONNECTION_ENVIRONMENT") or ""
            ).strip(),
            drill_workspace_environment=str(
                values.get("AIOPS_DRILL_WORKSPACE_ENVIRONMENT") or ""
            ).strip(),
            validation_source_root=str(
                values.get("AIOPS_ONTOLOGY_VALIDATION_SOURCE_ROOT") or ""
            ).strip(),
            validation_connection_id=str(
                values.get("AIOPS_ONTOLOGY_VALIDATION_CONNECTION_ID") or ""
            ).strip(),
            source_home=source_home,
        )


def _validate_publisher_capability_roots(roots: Mapping[str, str]) -> None:
    values = [
        _required(roots.get(name), name)
        for name in ("connection", "command", "dispatch", "publication")
    ]
    if not capability_roots_are_disjoint(values):
        raise ValueError(
            "publisher capability roots must be pairwise distinct and non-overlapping"
        )


def publisher_fabric_config(
    config: FabricRuntimeConfig, publisher_client_id: str
) -> FabricRuntimeConfig:
    """Replace any YAML/API credential before constructing Fabric clients."""
    return replace(
        config,
        auth=FabricAuthConfig(
            mode="managed_identity",
            tenant_id=config.auth.tenant_id,
            managed_identity_client_id=_required(
                publisher_client_id, "publisher_client_id"
            ),
        ),
    )


@dataclass(frozen=True)
class MaintenanceRuntimeBindings:
    """Server-owned, default-off Phase 14 maintenance selection.

    ``authorizer`` is Plan 04's publisher-side ``MaintenanceAuthorizer`` (shared
    authenticated policy reader); ``definition_fingerprint`` is the
    approved definition contract.  Only offline/local composition is accepted
    here; live runtimes stay closed until the exact authenticated authority/read/observer
    prerequisites are approved by Unified Deployment.
    """

    authorizer: object
    definition_fingerprint: Callable[[], str]
    expected_target: Mapping[str, str] | None = None
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    fault: Callable[[str], None] | None = None


def build_publisher_runtime(
    config: PublisherRuntimeConfig,
    *,
    maintenance: MaintenanceRuntimeBindings | None = None,
):
    # Maintenance is default-off and server-selected.  The approved read-only
    # reader/observer bindings are supplied by Unified Deployment after the
    # prerequisites; until then selecting maintenance fails startup closed
    # rather than silently running without independent authorization.
    if maintenance is None and build_production_reader() is not None:
        raise MaintenanceConfigError("maintenance_observer_bindings_unapproved")
    if (
        config.runtime_mode == "local"
        and config.source_home
        and config.validation_connection_id
    ):
        source_root = config.source_root_for(config.validation_connection_id)
        if (
            config.validation_source_root
            and source_root_digest(config.validation_source_root)
            != source_root_digest(source_root)
        ):
            raise PublicationSafetyError("local_validation_source_root_mismatch")
        config = replace(config, validation_source_root=source_root)
    if maintenance is None and (
        config.runtime_mode != "local"
        or not config.validation_source_root
        or not config.validation_connection_id
    ):
        raise PublicationSafetyError("deterministic_candidate_materializer_unqualified")
    if maintenance is not None:
        if config.runtime_mode == "production":
            raise MaintenanceConfigError("maintenance_live_bindings_unapproved")
        if (
            not callable(getattr(maintenance.authorizer, "authorize", None))
            or not callable(getattr(maintenance.authorizer, "authorize_restore", None))
            or not callable(maintenance.definition_fingerprint)
        ):
            raise MaintenanceConfigError("maintenance_bindings_unqualified")
        required_target = {
            "tenant_id",
            "subscription_id",
            "connection_id",
            "workspace_id",
            "item_id",
            "definition_fingerprint",
        }
        if (
            maintenance.expected_target is None
            or set(maintenance.expected_target) != required_target
            or any(not str(maintenance.expected_target.get(k) or "").strip() for k in required_target)
        ):
            raise MaintenanceConfigError("maintenance_target_binding_unqualified")
        if bool(config.validation_source_root) != bool(config.validation_connection_id):
            raise PublicationSafetyError("local_validation_source_config_incomplete")
    source_bound_maintenance = bool(
        maintenance is not None
        and config.runtime_mode == "local"
        and config.validation_source_root
        and config.validation_connection_id
    )
    _validate_publisher_capability_roots(config.roots)
    loaded = FabricRuntimeConfig.load(config.fabric_config)
    fabric_config = publisher_fabric_config(
        loaded, config.publisher_client_id
    )
    if fabric_config.local_onelake_root is None:
        raise PublicationSafetyError("remote_mutation_lock_unqualified")
    if maintenance is None or source_bound_maintenance:
        _validate_local_roots(config, fabric_config)
    if config.runtime_mode == "production":
        roots = [*config.roots.values(), str(fabric_config.source_data_root)]
        if not capability_roots_are_disjoint(roots):
            raise ValueError(
                "publisher and Fabric roots must be explicit and pairwise distinct "
                "and non-overlapping"
            )
    fabric = build_runtime(fabric_config)
    dataset = DatasetStore(config.roots["publication"])
    publication = dataset.authoritative_publisher(
        publisher_identity=config.publisher_client_id,
        approved_publisher_identity=config.publisher_client_id,
    )
    publisher = OntologyGenerationPublisher(
        publication,
        validator=OntologyValidator(
            allowed_triples={
                (str(row[0]), str(row[1]), str(row[2]))
                for row in ONTOLOGY_RELATIONSHIP_TYPES
            }
        ),
        approved_publisher_identity=config.publisher_client_id,
    )
    dispatches = PublisherDispatchStore(config.roots["dispatch"]).publisher()
    now = lambda: datetime.now(UTC)

    drill_control = build_drill_control(config)
    maintenance_authorizer = None
    if maintenance is None:
        service = fabric.service
        target = hashlib.sha256(
            str(service.onelake.table_uri("ontology", "entities")).encode()
        ).hexdigest()[:32]
        materializer = LocalDeterministicMaterializer(
            storage=publication,
            documents=OneLakeDocumentStore(config.roots["publication"]),
            service=service,
            target_id=target,
            connection_id=config.validation_connection_id,
            source_root=config.validation_source_root,
            clock=now,
        )
        service.ontology_product_reader = materializer.reader
        observers = ProductConsumerPorts(
            storage=publication,
            reader=materializer.reader,
            service=service,
            definition_fingerprint=vocabulary_fingerprint,
            clock=now,
        )
        consumer_check = MaintenanceConsumerCheck(
            ports=observers.ports(),
            definition_fingerprint=vocabulary_fingerprint,
            clock=now,
        )
        materialize = materializer
    else:
        service = fabric.service
        target = hashlib.sha256(
            str(service.onelake.table_uri("ontology", "entities")).encode()
        ).hexdigest()[:32]
        if source_bound_maintenance:
            expected_target = maintenance.expected_target
            if expected_target is None:
                raise MaintenanceConfigError("maintenance_target_binding_unqualified")
            materializer = LocalMaintenanceMaterializer(
                storage=publication,
                documents=OneLakeDocumentStore(config.roots["publication"]),
                service=service,
                authorizer=maintenance.authorizer,
                target_id=target,
                connection_id=config.validation_connection_id,
                source_root=config.validation_source_root,
                clock=maintenance.clock,
                expected_target=expected_target,
                definition_fingerprint=maintenance.definition_fingerprint,
                fault=maintenance.fault,
            )
        else:
            materializer = CandidateGenerationMaterializer(
                storage=publication,
                documents=OneLakeDocumentStore(config.roots["publication"]),
                service=service,
                authorizer=maintenance.authorizer,
                target_id=target,
                clock=maintenance.clock,
                expected_target=maintenance.expected_target,
                definition_fingerprint=maintenance.definition_fingerprint,
                fault=maintenance.fault,
            )
        service.ontology_product_reader = materializer.reader
        observers = ProductConsumerPorts(
            storage=publication,
            reader=materializer.reader,
            service=service,
            definition_fingerprint=maintenance.definition_fingerprint,
            clock=maintenance.clock,
        )
        consumer_check = MaintenanceConsumerCheck(
            ports=observers.ports(),
            definition_fingerprint=maintenance.definition_fingerprint,
            clock=maintenance.clock,
        )
        materialize = materializer
        maintenance_authorizer = maintenance.authorizer
    worker = PublisherWorker(
        dispatches=dispatches,
        publisher=publisher,
        publisher_identity=config.publisher_client_id,
        owner_id=f"publisher:{config.publisher_client_id}",
        fence_allocator=MonotonicFenceAllocator(
            OneLakeDocumentStore(config.roots["dispatch"])
        ),
        materialize=materialize,
        consumer_check=consumer_check,
        now=now,
        drill_control=drill_control,
        maintenance_authorizer=maintenance_authorizer,
    )
    intake = PublisherIntakeAdapter(
        registry=ConnectionRegistry(config.roots["connection"]),
        commands=PublisherCommandConsumer(config.roots["command"]),
        dispatches=dispatches,
        publication=publication,
        owner_id=f"publisher:{config.publisher_client_id}",
        now=now,
    )
    return worker, intake


def _validate_local_roots(
    config: PublisherRuntimeConfig, fabric_config: FabricRuntimeConfig
) -> None:
    roots = {
        **{
            name: _required(config.roots.get(name), name)
            for name in ("connection", "command", "dispatch", "publication")
        },
        "source": config.validation_source_root,
        "fabric_source": str(fabric_config.source_data_root),
        "sink": str(fabric_config.local_onelake_root or ""),
    }
    if config.drill_enabled:
        roots["drill"] = config.drill_root
    if any(not value or "://" in value for value in roots.values()):
        raise PublicationSafetyError("local_validation_roots_must_be_local")
    writable = {"command", "dispatch", "publication", "sink"}
    if config.drill_enabled:
        writable.add("drill")
    for name in writable:
        for other, right in roots.items():
            if name == other:
                continue
            if capability_roots_overlap(roots[name], right):
                raise PublicationSafetyError("local_validation_roots_overlap")


def build_drill_control(
    config: PublisherRuntimeConfig,
) -> PublisherDrillControl | None:
    if not config.drill_enabled:
        return None
    return PublisherDrillControl(
        DrillControlConfig(
            enabled=True,
            environment=config.environment,
            connection_environment=config.drill_connection_environment,
            workspace_environment=config.drill_workspace_environment,
            publisher_client_id=config.publisher_client_id,
            azure_client_id=config.publisher_client_id,
            drill_root=config.drill_root,
            protected_roots=tuple(config.roots.values()),
        )
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ontology-publisher")
    parser.add_argument(
        "command",
        choices=(
            "run-once",
            "drill-arm",
            "drill-inspect",
            "drill-resume",
            "drill-clean",
        ),
    )
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument("--drill-id", default="")
    parser.add_argument("--command-hash", default="")
    parser.add_argument("--fault", default="")
    parser.add_argument("--expires-at", default="")
    args = parser.parse_args(argv)
    config = PublisherRuntimeConfig.from_env()
    if args.command != "run-once":
        control = build_drill_control(config)
        if control is None:
            raise PermissionError("publisher drill control is disabled")
        moment = datetime.now(UTC)
        if args.command == "drill-arm":
            result = control.arm(
                drill_id=args.drill_id,
                target_command_hash=args.command_hash,
                fault=args.fault,
                issued_at=moment,
                expires_at=datetime.fromisoformat(args.expires_at),
            )
        elif args.command == "drill-inspect":
            result = control.inspect(now=moment)
        elif args.command == "drill-resume":
            control.resume(
                drill_id=args.drill_id,
                actor_client_id=config.publisher_client_id,
                now=moment,
            )
            result = control.inspect(now=moment)
        else:
            result = {
                "cleaned": control.clean(
                    actor_client_id=config.publisher_client_id,
                    now=moment,
                )
            }
        print(json.dumps(result, sort_keys=True))
        return 0
    worker, intake = build_publisher_runtime(config)
    intake_result = intake.process_one()
    worker_result = worker.run_once(limit=max(1, args.limit))
    print(json.dumps({"intake": intake_result, "worker": worker_result}, sort_keys=True))
    return 0 if worker_result["failed"] == 0 and not worker_result.get("blocked", 0) else 1


def _required(value: object, name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{name} must not be empty")
    return text


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
