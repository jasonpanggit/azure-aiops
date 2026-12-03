from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from fabric.auth import FabricAuthConfig
from fabric.config import FabricRuntimeConfig
from fabric.data_quality import DataQualityValidator
from fabric.dataset_mapper import ONTOLOGY_RELATIONSHIP_TYPES
from fabric.schema_registry import schema_for
from fabric.sync_service import FabricSyncService
from onboarding.inventory_coverage import InventoryCoverageError
from ontology.ontology_validator import OntologyValidator
from ontology_discovery import publisher_cli
from ontology_discovery.local_publication import LocalDeterministicMaterializer
from ontology_discovery.maintenance_admission import vocabulary_fingerprint
from ontology_discovery.maintenance_consumers import MaintenanceConsumerCheck
from ontology_discovery.maintenance_materialization import (
    MaterializationCritical,
    ProductConsumerPorts,
    _hash,
    _membership,
)
from ontology_discovery.publisher import (
    APPROVED_PUBLICATION_CHECKPOINTS,
    CONSUMER_FAMILIES,
    OntologyGenerationPublisher,
    PostCheckRollbackError,
    PublicationSafetyError,
)
from ontology_discovery.publisher_cli import PublisherRuntimeConfig
from ontology_discovery.publisher_worker import (
    PublisherWorker,
    _candidate_from_dispatch,
)
from ontology_discovery.source_binding import (
    source_root_digest,
    validate_source_binding,
    verify_bound_source,
)
from storage.datasets import DatasetStore, GenerationPointerConditions
from storage.delta_writer import DeltaWriteMode, DeltaWriter
from storage.locking import MonotonicFenceAllocator
from storage.onelake_documents import OneLakeDocumentStore
from storage.onelake_writer import OneLakeWriter
from tests.test_ontology_inventory_coverage import (
    _COST_RESOURCE,
    CONNECTION,
    _claimed_run,
    _cost_environment,
    _cost_response,
    _processor_environment,
    _service,
    simulate_publisher_completion,
)


def _produce(tmp_path, monkeypatch):
    clock, _, ingestion, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    run = _claimed_run(store, "logical-source-1", clock[0])
    asyncio.run(processor(CONNECTION, run))
    return clock, ingestion, dispatches, dispatches.coordinator().list_publish()[0]


def _local_worker(tmp_path, ingestion, dispatches, clock, *, fault=None):
    fabric = FabricSyncService(
        source_root=ingestion.config.output_dir,
        onelake=OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "lakehouse"),
        delta_writer=DeltaWriter(),
        validator=DataQualityValidator(),
    )
    publication = DatasetStore(tmp_path / "publication").authoritative_publisher(
        publisher_identity="publisher", approved_publisher_identity="publisher"
    )
    materializer = LocalDeterministicMaterializer(
        storage=publication,
        documents=OneLakeDocumentStore(str(tmp_path / "publication")),
        service=fabric,
        target_id="test-target",
        connection_id=CONNECTION.connection_id,
        source_root=ingestion.config.output_dir,
        clock=lambda: clock[0],
        fault=fault,
    )
    fabric.ontology_product_reader = materializer.reader
    observers = ProductConsumerPorts(
        storage=publication,
        reader=materializer.reader,
        service=fabric,
        definition_fingerprint=vocabulary_fingerprint,
        clock=lambda: clock[0],
    )
    worker = PublisherWorker(
        dispatches=dispatches.publisher(),
        publisher=OntologyGenerationPublisher(
            publication,
            validator=OntologyValidator(
                allowed_triples={tuple(row) for row in ONTOLOGY_RELATIONSHIP_TYPES}
            ),
            approved_publisher_identity="publisher",
        ),
        publisher_identity="publisher",
        owner_id="worker",
        fence_allocator=MonotonicFenceAllocator(
            OneLakeDocumentStore(str(tmp_path / "dispatch"))
        ),
        materialize=materializer,
        consumer_check=MaintenanceConsumerCheck(
            ports=observers.ports(),
            definition_fingerprint=vocabulary_fingerprint,
            clock=lambda: clock[0],
        ),
        now=lambda: clock[0],
    )
    return worker, materializer, fabric, publication


def _freeze_publisher_clock(monkeypatch, clock):
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0] if tz is None else clock[0].astimezone(tz)

    monkeypatch.setattr(publisher_cli, "datetime", FixedClock)


def _runtime_worker(tmp_path, monkeypatch, ingestion, clock, *, source_home=""):
    fabric = FabricSyncService(
        source_root=ingestion.config.output_dir,
        onelake=OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "lakehouse"),
        delta_writer=DeltaWriter(),
        validator=DataQualityValidator(),
    )
    fabric_config = FabricRuntimeConfig(
        auth=FabricAuthConfig(mode="managed_identity"),
        source_data_root=ingestion.config.output_dir,
        local_onelake_root=tmp_path / "lakehouse",
        workspace_id="workspace",
        lakehouse_id="lakehouse",
    )
    _freeze_publisher_clock(monkeypatch, clock)
    monkeypatch.setattr(
        publisher_cli.FabricRuntimeConfig, "load", lambda _path: fabric_config
    )
    monkeypatch.setattr(
        publisher_cli, "build_runtime", lambda _config: SimpleNamespace(service=fabric)
    )
    config = PublisherRuntimeConfig(
        roots={
            name: str(tmp_path / name)
            for name in ("connection", "command", "dispatch", "publication")
        },
        fabric_config=str(tmp_path / "fabric.yaml"),
        publisher_client_id="publisher",
        runtime_mode="local",
        capabilities={},
        validation_source_root="" if source_home else str(ingestion.config.output_dir),
        validation_connection_id=CONNECTION.connection_id,
        source_home=str(source_home),
    )
    worker, _intake = publisher_cli.build_publisher_runtime(config)
    return worker, worker._materialize, fabric, worker._publisher._storage


def test_local_runtime_resolves_shared_source_for_actual_dispatch(tmp_path, monkeypatch):
    from ontology_discovery import runtime as discovery_runtime

    clock, source, _, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    home = tmp_path / "source-home"
    ingestion = _service(
        home / "connections" / CONNECTION.connection_id,
        source,
        lambda: clock[0],
    )
    monkeypatch.setattr(
        discovery_runtime, "build_connection_ingestion", lambda *args, **kwargs: ingestion
    )
    run = _claimed_run(store, "logical-source-1", clock[0])
    asyncio.run(processor(CONNECTION, run))
    dispatch_id = dispatches.coordinator().list_publish()[0]["dispatch_id"]

    worker, materializer, _, publication = _runtime_worker(
        tmp_path, monkeypatch, ingestion, clock, source_home=home
    )
    assert str(materializer._source_root) == str(ingestion.config.output_dir)
    assert worker.run_once(limit=1)["succeeded"] == 1
    assert publication.read_pointer().pointer is not None
    assert dispatches.publisher().get_publish(dispatch_id)["status"] == "succeeded"


def test_local_runtime_rejects_conflicting_shared_and_explicit_source(tmp_path, monkeypatch):
    config = PublisherRuntimeConfig(
        roots={},
        fabric_config="unused",
        publisher_client_id="publisher",
        runtime_mode="local",
        capabilities={},
        source_home=str(tmp_path / "source-home"),
        validation_source_root=str(tmp_path / "other-source"),
        validation_connection_id=CONNECTION.connection_id,
    )
    monkeypatch.setattr(publisher_cli, "build_production_reader", lambda: None)
    with pytest.raises(PublicationSafetyError, match="local_validation_source_root_mismatch"):
        publisher_cli.build_publisher_runtime(config)


@pytest.mark.parametrize(
    ("source", "control", "sink", "reason"),
    [
        ("source", "source", "sink", "source_control"),
        ("source", "source/nested", "sink", "source_control"),
        ("source/nested", "source", "sink", "source_control"),
        ("source", "control", "control", "control_sink"),
        ("source", "control", "control/nested", "control_sink"),
        ("source", "control/nested", "control", "control_sink"),
        ("source", "control", "source", "source_sink"),
        ("source", "control", "source/nested", "source_sink"),
    ],
)
def test_local_materializer_rejects_overlapping_capability_roots(
    tmp_path, source, control, sink, reason
):
    root = tmp_path / control
    with pytest.raises(PublicationSafetyError, match=f"local_validation_{reason}_overlap"):
        LocalDeterministicMaterializer(
            storage=SimpleNamespace(document_root=root),
            documents=OneLakeDocumentStore(root),
            service=SimpleNamespace(onelake=SimpleNamespace(local_root=tmp_path / sink)),
            target_id="test-target",
            connection_id=CONNECTION.connection_id,
            source_root=tmp_path / source,
            clock=datetime.now,
        )
    assert not root.exists()


def test_local_materializer_rejects_symlinked_source_control_alias(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    alias = tmp_path / "source-alias"
    alias.symlink_to(source, target_is_directory=True)
    with pytest.raises(PublicationSafetyError, match="local_validation_source_control_overlap"):
        LocalDeterministicMaterializer(
            storage=SimpleNamespace(document_root=source),
            documents=OneLakeDocumentStore(source),
            service=SimpleNamespace(onelake=SimpleNamespace(local_root=tmp_path / "sink")),
            target_id="test-target",
            connection_id=CONNECTION.connection_id,
            source_root=alias,
            clock=datetime.now,
        )


@pytest.mark.parametrize("source_available", [True, False])
def test_real_local_cli_handles_bound_source(tmp_path, monkeypatch, capsys, source_available):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    _freeze_publisher_clock(monkeypatch, clock)
    validation_source = (
        ingestion.config.output_dir if source_available else tmp_path / "missing-source"
    )
    config_path = tmp_path / "fabric.yaml"
    config_path.write_text(
        json.dumps(
            {
                "fabric": {
                    "workspace_id": "workspace",
                    "lakehouse_id": "lakehouse",
                    "source_data_root": str(ingestion.config.output_dir),
                    "local_onelake_root": str(tmp_path / "lakehouse"),
                }
            }
        ),
        encoding="utf-8",
    )
    environment = {
        "AIOPS_IDENTITY_CLASS": "publisher",
        "AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID": "publisher",
        "AZURE_CLIENT_ID": "publisher",
        "AIOPS_RUNTIME_MODE": "local",
        "AIOPS_FABRIC_CONFIG": str(config_path),
        "AIOPS_ONTOLOGY_VALIDATION_SOURCE_ROOT": str(validation_source),
        "AIOPS_ONTOLOGY_VALIDATION_CONNECTION_ID": CONNECTION.connection_id,
        **{
            variable: str(tmp_path / name)
            for name, variable in (
                ("connection", "AIOPS_CONNECTION_HOME"),
                ("command", "AIOPS_ONTOLOGY_COMMAND_HOME"),
                ("dispatch", "AIOPS_ONTOLOGY_DISPATCH_HOME"),
                ("publication", "AIOPS_ONTOLOGY_PUBLICATION_HOME"),
            )
        },
    }
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    for key in (
        "AIOPS_ONTOLOGY_STATE_HOME",
        "AIOPS_ONTOLOGY_DRILL_ENABLED",
        "ONTOLOGY_MAINTENANCE_TRUST_CONFIG",
        "ONTOLOGY_MAINTENANCE_TRUST_CONFIG_SECRET_ID",
        "ONTOLOGY_MAINTENANCE_POLICY_CONFIG",
    ):
        monkeypatch.delenv(key, raising=False)

    status = publisher_cli.main(["run-once", "--limit", "1"])
    result = json.loads(capsys.readouterr().out)
    finished = dispatches.publisher().get_publish(dispatch["dispatch_id"])
    publication = DatasetStore(tmp_path / "publication").authoritative_publisher(
        publisher_identity="publisher", approved_publisher_identity="publisher"
    )
    if not source_available:
        assert status == 1
        assert result["worker"]["blocked"] == 1
        assert finished["status"] == "pending"
        assert publication.read_pointer().pointer is None
        return
    assert status == 0
    assert result["worker"]["succeeded"] == 1
    assert finished["status"] == "succeeded"
    generation = publication.read_pointer().pointer.active_generation
    staged = publication.read_generation(generation)
    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "lakehouse")
    physical = DeltaWriter().read(onelake.table_uri("ontology", "entities"))
    assert staged["entities"]
    assert {row["resource_id"] for row in physical} == {
        row["resource_id"] for row in staged["entities"]
    }


def test_real_dispatch_binds_and_verifies_exact_ingestion_source(tmp_path, monkeypatch):
    clock, ingestion, _, dispatch = _produce(tmp_path, monkeypatch)
    binding = dispatch["candidate"]["source_binding"]

    assert binding["logical_source_generation"] == "logical-source-1"
    assert binding["ingestion_generation"] == ingestion.state.load()["lastRunId"]
    assert binding["ingestion_generation"] != binding["logical_source_generation"]
    assert verify_bound_source(
        binding,
        connection_id=CONNECTION.connection_id,
        logical_source_generation=dispatch["source_generation_id"],
        source_root=ingestion.config.output_dir,
        now=clock[0],
    ) == binding


def test_source_binding_rejects_missing_cross_scope_and_wrong_roots(tmp_path, monkeypatch):
    clock, ingestion, _, dispatch = _produce(tmp_path, monkeypatch)
    binding = dispatch["candidate"]["source_binding"]
    assert validate_source_binding(
        binding,
        connection_id=CONNECTION.connection_id.upper(),
        logical_source_generation=dispatch["source_generation_id"],
    ) == binding
    for bad in (None, {}, {**binding, "connection_id": "different"}):
        with pytest.raises(ValueError, match="ingestion_source_binding"):
            validate_source_binding(
                bad,
                connection_id=CONNECTION.connection_id,
                logical_source_generation=dispatch["source_generation_id"],
            )
    with pytest.raises(ValueError, match="root_conflict"):
        verify_bound_source(
            binding,
            connection_id=CONNECTION.connection_id,
            logical_source_generation=dispatch["source_generation_id"],
            source_root=tmp_path / "wrong-root",
            now=clock[0],
        )
    assert not (tmp_path / "wrong-root").exists()
    with pytest.raises(ValueError, match="manifest_conflict"):
        verify_bound_source(
            {**binding, "manifest_digest": "0" * 64},
            connection_id=CONNECTION.connection_id,
            logical_source_generation=dispatch["source_generation_id"],
            source_root=ingestion.config.output_dir,
            now=clock[0],
        )
    with pytest.raises(InventoryCoverageError):
        verify_bound_source(
            binding,
            connection_id=CONNECTION.connection_id,
            logical_source_generation=dispatch["source_generation_id"],
            source_root=ingestion.config.output_dir,
            now=clock[0] + timedelta(days=2),
        )


def test_onelake_root_identity_keeps_path_case_and_accepts_filesystem_authority():
    root = "abfss://workspace@onelake.dfs.fabric.microsoft.com/Lake/Files/Input"
    assert source_root_digest(root) == source_root_digest(root + "/")
    assert source_root_digest(root) != source_root_digest(root.replace("/Lake/", "/lake/"))
    with pytest.raises(ValueError, match="root_invalid"):
        source_root_digest(root + "?token=secret")


def test_missing_source_is_blocked_before_dispatch_claim(tmp_path, monkeypatch, caplog):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    before = copy.deepcopy(dispatches.publisher().get_publish(dispatch["dispatch_id"]))
    source = Path(ingestion.config.output_dir) / "generations" / (
        dispatch["candidate"]["source_binding"]["ingestion_generation"]
    )
    (source / "entities" / "CostActual.jsonl").unlink()
    worker, _, _, publication = _local_worker(tmp_path, ingestion, dispatches, clock)

    result = worker.run_once(limit=1)
    assert result["blocked"] == 1
    assert "reason_code=ingestion_artifact_missing" in caplog.text
    assert str(source) not in caplog.text
    assert dispatches.publisher().get_publish(dispatch["dispatch_id"]) == before
    assert publication.read_pointer().pointer is None


def test_source_bound_candidate_rejects_inventory_replay_before_staging(
    tmp_path, monkeypatch
):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    worker, _, _, publication = _local_worker(tmp_path, ingestion, dispatches, clock)
    candidate = _candidate_from_dispatch(dispatch)
    replay_calls = []

    def replay(published):
        replay_calls.append(published.source_generation)
        return {"status": "completed"}

    with pytest.raises(PublicationSafetyError, match="source_bound_candidate_materializer_required"):
        worker._publisher.publish(
            candidate,
            publisher_identity="publisher",
            checkpoint_ids=APPROVED_PUBLICATION_CHECKPOINTS,
            pointer_conditions=GenerationPointerConditions.initial(),
            owner_id="worker",
            fence=1,
            consumer_compatibility={family: True for family in CONSUMER_FAMILIES},
            cancellation_check=lambda: False,
            lease_guard=lambda: None,
            materialize_generation=replay,
        )

    assert replay_calls == []
    assert not publication.generation_exists(candidate.generation_id)
    assert publication.read_pointer().pointer is None


def test_source_bound_candidate_requires_completed_physical_materialization(
    tmp_path, monkeypatch
):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    worker, _, _, publication = _local_worker(tmp_path, ingestion, dispatches, clock)
    candidate = _candidate_from_dispatch(dispatch)
    released = []

    class IncompleteMaterializer:
        maintenance_candidate_bound = True

        def bind(self, **_kwargs):
            pass

        def preflight(self, candidate):
            worker._materialize.preflight(candidate)

        def __call__(self, _candidate):
            return {"status": "not_required"}

        def recover_after_failure(self, *_args, **_kwargs):
            return {"target_generation": None}

        def release(self):
            released.append(True)

    with pytest.raises(PublicationSafetyError, match="Fabric materialization failed"):
        worker._publisher.publish(
            candidate,
            publisher_identity="publisher",
            checkpoint_ids=APPROVED_PUBLICATION_CHECKPOINTS,
            pointer_conditions=GenerationPointerConditions.initial(),
            owner_id="worker",
            fence=1,
            consumer_compatibility={family: True for family in CONSUMER_FAMILIES},
            cancellation_check=lambda: False,
            lease_guard=lambda: None,
            materialize_generation=IncompleteMaterializer(),
        )

    assert released == [True]
    assert publication.read_pointer().pointer is None


@pytest.mark.parametrize(
    ("worker_result", "expected_status"),
    [
        ({"failed": 0, "succeeded": 0}, 0),
        ({"failed": 0, "blocked": 1}, 1),
        ({"failed": 1}, 1),
    ],
)
def test_publisher_cli_reports_blocked_or_failed_dispatches(
    monkeypatch, capsys, worker_result, expected_status
):
    monkeypatch.setattr(PublisherRuntimeConfig, "from_env", lambda: object())
    worker = SimpleNamespace(run_once=lambda **_kwargs: worker_result)
    intake = SimpleNamespace(process_one=dict)
    monkeypatch.setattr(
        publisher_cli, "build_publisher_runtime", lambda _config: (worker, intake)
    )

    assert publisher_cli.main(["run-once"]) == expected_status
    assert json.loads(capsys.readouterr().out)["worker"] == worker_result


def test_legacy_dispatch_is_left_unchanged_before_claim(tmp_path, monkeypatch):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    candidate = copy.deepcopy(dispatch["candidate"])
    candidate.pop("source_binding")
    legacy, _ = dispatches.coordinator().create_publish(
        run_id="legacy-run",
        connection_id=CONNECTION.connection_id,
        source_generation_id=dispatch["source_generation_id"],
        candidate=candidate,
        now=clock[0] - timedelta(seconds=1),
    )
    before = copy.deepcopy(dispatches.publisher().get_publish(legacy["dispatch_id"]))
    worker, _, _, publication = _local_worker(tmp_path, ingestion, dispatches, clock)

    assert worker.run_once(limit=1)["blocked"] == 1
    assert dispatches.publisher().get_publish(legacy["dispatch_id"]) == before
    assert publication.read_pointer().pointer is None


@pytest.mark.parametrize(
    ("source", "model_derived"),
    [("model", False), ("ai", False), ("llm", False), ("deterministic", True)],
)
def test_model_rows_are_blocked_before_local_dispatch_claim(
    tmp_path, monkeypatch, source, model_derived
):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    candidate = copy.deepcopy(dispatch["candidate"])
    candidate["relationships"].append(
        {"source": source, "model_derived": model_derived}
    )
    blocked, _ = dispatches.coordinator().create_publish(
        run_id=f"model-{source}",
        connection_id=CONNECTION.connection_id,
        source_generation_id=dispatch["source_generation_id"],
        candidate=candidate,
        now=clock[0] - timedelta(seconds=1),
    )
    before = copy.deepcopy(dispatches.publisher().get_publish(blocked["dispatch_id"]))
    worker, _, _, publication = _local_worker(tmp_path, ingestion, dispatches, clock)

    assert worker.run_once(limit=1)["blocked"] == 1
    assert dispatches.publisher().get_publish(blocked["dispatch_id"]) == before
    assert publication.read_pointer().pointer is None


def test_real_candidate_materializes_retained_cost_row(tmp_path, monkeypatch):
    responses = [
        _cost_response([[12.0, "20260907", "AUD", _COST_RESOURCE, "rg-prod", "Compute"]])
    ]
    clock, _, ingestion, store, dispatches, processor = _cost_environment(
        tmp_path, monkeypatch, responses
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    simulate_publisher_completion(dispatches, first["run_id"], clock[0])
    ingestion.config = replace(ingestion.config, cost_management_enabled=False)
    clock[0] += timedelta(minutes=1)
    second = _claimed_run(store, "source-2", clock[0])
    asyncio.run(processor(CONNECTION, second))
    dispatch = next(
        row for row in dispatches.coordinator().list_publish()
        if row["run_id"] == second["run_id"]
    )
    cost_ids = {
        row["resource_id"]
        for row in dispatch["candidate"]["entities"]
        if row["entity_type"] == "CostActual"
    }
    assert cost_ids
    worker, materializer, fabric, publication = _runtime_worker(
        tmp_path, monkeypatch, ingestion, clock
    )

    result = worker.run_once(limit=1)
    assert result["succeeded"] == 1, result
    pointer = publication.read_pointer().pointer
    assert pointer is not None
    assert pointer.active_generation == dispatch["candidate"]["generation_id"]
    receipt = materializer.receipts.latest(pointer.active_generation)
    assert receipt is not None and materializer.reader.verify(receipt)
    rows = fabric.delta.read(fabric.onelake.table_uri("ontology", "entities"))
    assert cost_ids <= {row["resource_id"] for row in rows}
    staged = publication.read_generation(pointer.active_generation)
    assert staged["lineage"]["source_binding"] == dispatch["candidate"]["source_binding"]


def test_source_artifact_mutation_is_detected_before_claim(tmp_path, monkeypatch):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    binding = dispatch["candidate"]["source_binding"]
    path = (
        Path(ingestion.config.output_dir)
        / "generations"
        / binding["ingestion_generation"]
        / "entities"
        / "CostActual.jsonl"
    )
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"resource_id": "tampered"}) + "\n")
    before = copy.deepcopy(dispatches.publisher().get_publish(dispatch["dispatch_id"]))
    worker, _, _, publication = _local_worker(tmp_path, ingestion, dispatches, clock)

    assert worker.run_once(limit=1)["blocked"] == 1
    assert dispatches.publisher().get_publish(dispatch["dispatch_id"]) == before
    assert publication.read_pointer().pointer is None


def test_live_runtime_refuses_unqualified_deterministic_materialization(monkeypatch):
    monkeypatch.setattr(publisher_cli, "build_production_reader", lambda: None)
    config = PublisherRuntimeConfig(
        roots={},
        fabric_config="",
        publisher_client_id="publisher",
        runtime_mode="production",
        capabilities={},
        validation_source_root="/tmp/local-only",
        validation_connection_id="connection-a",
    )
    with pytest.raises(PublicationSafetyError, match="materializer_unqualified"):
        publisher_cli.build_publisher_runtime(config)


@pytest.mark.parametrize(
    "bad_root",
    ["remote_dispatch", "overlapping_source", "remote_sink", "remote_drill", "overlapping_drill"],
)
def test_local_runtime_rejects_unisolated_roots_before_opening_fabric(
    tmp_path, monkeypatch, bad_root
):
    roots = {
        name: str(tmp_path / name)
        for name in ("connection", "command", "dispatch", "publication")
    }
    source = tmp_path / "source"
    local_sink = tmp_path / "lakehouse"
    drill_root = ""
    if bad_root == "remote_dispatch":
        roots["dispatch"] = (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/dispatch"
        )
    elif bad_root == "overlapping_source":
        source = Path(roots["publication"]) / "source"
    elif bad_root == "remote_sink":
        local_sink = None
    elif bad_root == "remote_drill":
        drill_root = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/drill"
    else:
        drill_root = str(source / "drill")
    config = PublisherRuntimeConfig(
        roots=roots,
        fabric_config="unused",
        publisher_client_id="publisher",
        runtime_mode="local",
        capabilities={},
        validation_source_root=str(source),
        validation_connection_id=CONNECTION.connection_id,
        drill_enabled=bool(drill_root),
        drill_root=drill_root,
    )
    fabric_config = FabricRuntimeConfig(
        auth=FabricAuthConfig(mode="managed_identity"),
        source_data_root=tmp_path / "fabric-source",
        local_onelake_root=local_sink,
    )
    monkeypatch.setattr(publisher_cli, "build_production_reader", lambda: None)
    monkeypatch.setattr(
        publisher_cli.FabricRuntimeConfig, "load", lambda _path: fabric_config
    )
    monkeypatch.setattr(
        publisher_cli,
        "build_runtime",
        lambda _config: pytest.fail("unisolated runtime was opened"),
    )

    with pytest.raises(PublicationSafetyError):
        publisher_cli.build_publisher_runtime(config)


def test_partial_first_publication_does_not_promote_or_reuse_dirty_sink(
    tmp_path, monkeypatch
):
    clock, ingestion, dispatches, _ = _produce(tmp_path, monkeypatch)

    def fault(point):
        if point == "before_table_write:5":
            raise RuntimeError("injected partial write")

    worker, materializer, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock, fault=fault
    )
    assert worker.run_once(limit=1)["failed"] == 1
    assert publication.read_pointer().pointer is None
    assert materializer.reader.read_ontology() == ([], [])

    clock[0] += timedelta(minutes=2)
    restarted, _, _, _ = _local_worker(tmp_path, ingestion, dispatches, clock)
    assert restarted.run_once(limit=1)["failed"] == 1
    assert publication.read_pointer().pointer is None


def test_existing_unowned_local_products_are_not_overwritten(tmp_path, monkeypatch):
    clock, ingestion, dispatches, _ = _produce(tmp_path, monkeypatch)
    worker, _, fabric, publication = _local_worker(tmp_path, ingestion, dispatches, clock)
    uri = fabric.onelake.table_uri("ontology", "entities")
    sentinel = {
        "tenant_id": "other",
        "subscription_id": "other",
        "resource_id": "sentinel",
        "timestamp": "2026-09-07T06:30:00Z",
        "change_version": "v1",
        "ingestion_run_id": "other",
    }
    fabric.delta.write(uri, [sentinel], mode="overwrite")

    assert worker.run_once(limit=1)["failed"] == 1
    assert publication.read_pointer().pointer is None
    assert fabric.delta.read(uri) == [sentinel]


def test_staged_source_binding_tampering_is_refused_before_sink_write(
    tmp_path, monkeypatch
):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    documents = OneLakeDocumentStore(str(tmp_path / "publication"))
    generation = dispatch["candidate"]["generation_id"]
    changed = [False]

    def fault(point):
        if point == "before_table_write:1" and not changed[0]:
            name = f"generations/{generation}/lineage.json"
            snapshot = documents.read_snapshot(name)
            lineage = copy.deepcopy(snapshot.payload)
            lineage["source_binding"]["manifest_digest"] = "0" * 64
            documents.replace_if_match(name, lineage, expected_etag=snapshot.etag)
            changed[0] = True

    worker, _, fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock, fault=fault
    )
    assert worker.run_once(limit=1)["failed"] == 1
    assert changed[0]
    assert publication.read_pointer().pointer is None
    assert fabric.delta.version(fabric.onelake.table_uri("ontology", "entities")) is None


def test_candidate_source_binding_changed_before_pointer_cas_is_refused(
    tmp_path, monkeypatch
):
    clock, ingestion, dispatches, _dispatch = _produce(tmp_path, monkeypatch)
    worker, materializer, _fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    verify = materializer.verify_before_cas
    calls = 0

    def change_candidate_on_final_check(candidate):
        nonlocal calls
        calls += 1
        if calls == 2:
            candidate.source_binding["manifest_digest"] = "0" * 64
        return verify(candidate)

    monkeypatch.setattr(materializer, "verify_before_cas", change_candidate_on_final_check)
    result = worker.run_once(limit=1)
    assert calls == 2
    assert result["succeeded"] == 0
    assert publication.read_pointer().pointer is None
    assert materializer.reader.read_ontology() == ([], [])


def test_partial_update_restores_prior_products_before_retry(tmp_path, monkeypatch):
    clock, _, ingestion, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    worker, materializer, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(limit=1)["succeeded"] == 1
    predecessor = publication.read_pointer().pointer.active_generation
    prior_entities, prior_relationships = materializer.reader.read_ontology()

    clock[0] += timedelta(minutes=1)
    second = _claimed_run(store, "source-2", clock[0])
    asyncio.run(processor(CONNECTION, second))
    failed = [False]

    def fault(point):
        if point == "before_table_write:5" and not failed[0]:
            failed[0] = True
            raise RuntimeError("injected partial update")

    worker, recovered, _, _ = _local_worker(
        tmp_path, ingestion, dispatches, clock, fault=fault
    )
    result = worker.run_once(limit=1)
    assert result["failed"] == 1, result
    assert failed[0]
    assert publication.read_pointer().pointer.active_generation == predecessor
    assert recovered.reader.read_ontology() == (prior_entities, prior_relationships)
    assert recovered.reader.verify(recovered.receipts.latest(predecessor))

    clock[0] += timedelta(minutes=1)
    restarted, _, _, _ = _local_worker(tmp_path, ingestion, dispatches, clock)
    result = restarted.run_once(limit=1)
    assert result["succeeded"] == 1, result
    assert publication.read_pointer().pointer.active_generation != predecessor


@pytest.mark.parametrize("fail_post_receipt", [False, True])
def test_failed_postcheck_restores_predecessor_and_physical_products(
    tmp_path, monkeypatch, fail_post_receipt
):
    clock, _, ingestion, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    worker, materializer, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(limit=1)["succeeded"] == 1
    predecessor = publication.read_pointer().pointer.active_generation
    expected = materializer.reader.read_ontology()

    clock[0] += timedelta(minutes=1)
    second = _claimed_run(store, "source-2", clock[0])
    asyncio.run(processor(CONNECTION, second))
    worker, materializer, _, _ = _local_worker(tmp_path, ingestion, dispatches, clock)
    check = worker._consumer_check
    record_step = worker._dispatches.record_step_receipt
    failed_dispatch = []

    def fail_new_post(stage, generation_id):
        result = dict(check(stage, generation_id))
        if stage == "post" and generation_id != predecessor:
            result["fabric"] = False
        return result

    worker._consumer_check = fail_new_post
    if fail_post_receipt:
        def fail_post_check_receipt(*args, **kwargs):
            if kwargs["step"] == "post_check":
                failed_dispatch.append(args[0])
                raise OSError("post-check receipt unavailable")
            return record_step(*args, **kwargs)

        monkeypatch.setattr(worker._dispatches, "record_step_receipt", fail_post_check_receipt)
    result = worker.run_once(limit=1)
    assert result["failed"] == 1, result
    assert publication.read_pointer().pointer.active_generation == predecessor
    assert materializer.reader.read_ontology() == expected
    assert materializer.reader.verify(materializer.receipts.latest(predecessor))
    if fail_post_receipt:
        failed = dispatches.publisher().get_publish(failed_dispatch[0])
        assert failed["status"] == "failed"
        assert failed["reason_code"] == "post_check_failed_rolled_back"
        assert failed["terminal_receipt"]["post_check_receipt_error_class"] == "OSError"


def test_corrupt_post_promotion_catalog_restores_predecessor(tmp_path, monkeypatch):
    clock, _, ingestion, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    worker, materializer, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(limit=1)["succeeded"] == 1
    predecessor = publication.read_pointer().pointer.active_generation
    expected = materializer.reader.read_ontology()

    clock[0] += timedelta(minutes=1)
    second = _claimed_run(store, "source-2", clock[0])
    asyncio.run(processor(CONNECTION, second))
    target = {}

    def corrupt_catalog(point):
        if point == "after_pointer_commit":
            target["fabric"].onelake.write_json(
                "ontology/metadata/catalog.json", {"invalid": True}
            )

    worker, materializer, fabric, _ = _local_worker(
        tmp_path, ingestion, dispatches, clock, fault=corrupt_catalog
    )
    target["fabric"] = fabric
    assert worker.run_once(limit=1)["failed"] == 1
    assert publication.read_pointer().pointer.active_generation == predecessor
    assert materializer.reader.read_ontology() == expected
    assert materializer.reader.verify(materializer.receipts.latest(predecessor))
    assert materializer._catalog_read()["generationId"] == predecessor


@pytest.mark.parametrize("crash_point", ["after_materialized", "after_pointer_commit"])
def test_restart_finishes_crashed_publication_without_blind_replay(
    tmp_path, monkeypatch, crash_point
):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)

    class SimulatedCrash(BaseException):
        pass

    def fault(point):
        if point == crash_point:
            raise SimulatedCrash()

    worker, materializer, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock, fault=fault
    )
    with pytest.raises(SimulatedCrash):
        worker.run_once(limit=1)
    receipt = materializer.receipts.latest(dispatch["candidate"]["generation_id"])
    assert receipt is not None
    versions = {name: item["version"] for name, item in receipt["products"].items()}

    clock[0] += timedelta(seconds=61)
    restarted, recovered, _, _ = _local_worker(tmp_path, ingestion, dispatches, clock)
    result = restarted.run_once(limit=1)
    assert result["succeeded"] == 1, result
    assert publication.read_pointer().pointer.active_generation == dispatch["candidate"]["generation_id"]
    current = recovered.receipts.latest(dispatch["candidate"]["generation_id"])
    assert {name: item["version"] for name, item in current["products"].items()} == versions
    assert recovered.reader.verify(current)


def test_sync_writer_and_candidate_use_same_physical_exclusion(tmp_path, monkeypatch):
    clock, ingestion, dispatches, _ = _produce(tmp_path, monkeypatch)
    worker, _, fabric, publication = _local_worker(tmp_path, ingestion, dispatches, clock)

    with fabric.onelake.sync_lock():
        assert worker.run_once(limit=1)["failed"] == 1
        assert publication.read_pointer().pointer is None
    clock[0] += timedelta(minutes=1)
    restarted, _, _, _ = _local_worker(tmp_path, ingestion, dispatches, clock)
    assert restarted.run_once(limit=1)["succeeded"] == 1


@pytest.mark.parametrize("catalog_state", ["tampered", "missing", "malformed"])
def test_export_observer_reads_physical_catalog(tmp_path, monkeypatch, catalog_state):
    clock, ingestion, dispatches, _ = _produce(tmp_path, monkeypatch)
    worker, materializer, fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(limit=1)["succeeded"] == 1
    generation = publication.read_pointer().pointer.active_generation
    observer = ProductConsumerPorts(
        storage=publication,
        reader=materializer.reader,
        service=fabric,
        definition_fingerprint=vocabulary_fingerprint,
        clock=lambda: clock[0],
    ).ports()["export"]
    assert observer.observe("export", generation, "active").status == "pass"

    catalog = tmp_path / "lakehouse" / "Files" / "ontology" / "metadata" / "catalog.json"
    if catalog_state == "tampered":
        fabric.onelake.write_json("ontology/metadata/catalog.json", {"invalid": True})
    elif catalog_state == "missing":
        catalog.unlink()
    else:
        catalog.write_text("{", encoding="utf-8")

    assert observer.observe("export", generation, "active").status == "fail"


def test_corrupt_catalog_blocks_pointer_promotion(tmp_path, monkeypatch):
    clock, ingestion, dispatches, _ = _produce(tmp_path, monkeypatch)
    target = {}

    def corrupt_catalog(point):
        if point == "after_materialized":
            target["fabric"].onelake.write_json(
                "ontology/metadata/catalog.json", {"invalid": True}
            )

    worker, _, fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock, fault=corrupt_catalog
    )
    target["fabric"] = fabric

    assert worker.run_once(limit=1)["failed"] == 1
    assert publication.read_pointer().pointer is None


def test_incomplete_rehashed_receipt_cannot_promote(tmp_path, monkeypatch):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    generation = dispatch["candidate"]["generation_id"]
    documents = OneLakeDocumentStore(str(tmp_path / "publication"))
    changed = []

    def omit_product(point):
        if point != "after_materialized":
            return
        name = f"maintenance/products/{generation}/00000001.json"
        snapshot = documents.read_snapshot(name)
        receipt = copy.deepcopy(snapshot.payload)
        product = next(
            name for name, details in receipt["products"].items()
            if name.startswith("ontology_rel_") and details["rows"]
        )
        receipt["products"].pop(product)
        receipt.pop("receipt_digest")
        canonical = json.dumps(
            receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        receipt["receipt_digest"] = hashlib.sha256(canonical.encode()).hexdigest()
        documents.replace_if_match(name, receipt, expected_etag=snapshot.etag)
        changed.append(product)

    worker, _, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock, fault=omit_product
    )
    assert worker.run_once(limit=1)["failed"] == 1
    assert changed
    assert publication.read_pointer().pointer is None


def test_rehashed_receipt_matching_wrong_physical_product_cannot_promote(
    tmp_path, monkeypatch
):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    generation = dispatch["candidate"]["generation_id"]
    documents = OneLakeDocumentStore(str(tmp_path / "publication"))
    target = {}
    forged = []

    def alter_product(point):
        if point != "after_materialized":
            return
        materializer, fabric = target["materializer"], target["fabric"]
        name = f"maintenance/products/{generation}/00000001.json"
        snapshot = documents.read_snapshot(name)
        receipt = copy.deepcopy(snapshot.payload)
        table = "ontology_entities"
        uri = fabric.onelake.table_uri("ontology", "entities")
        rows = fabric.delta.read(uri, version=receipt["products"][table]["version"])
        assert rows
        rows[0]["resource_id"] += "/forged"
        result = fabric.delta.write(
            uri, rows, mode=DeltaWriteMode.OVERWRITE, schema=schema_for(table),
            skip_unchanged=False,
        )
        receipt["products"][table] = {
            "rows": len(rows),
            "version": result.version,
            "hash": _hash(_membership(rows, table)),
        }
        catalog = materializer._catalog_read()
        entry = next(item for item in catalog["tables"] if item["name"] == table)
        entry["deltaVersion"] = result.version
        fabric.onelake.write_json("ontology/metadata/catalog.json", catalog)
        receipt["catalog_hash"] = _hash(catalog)
        receipt.pop("receipt_digest")
        receipt["receipt_digest"] = _hash(receipt)
        documents.replace_if_match(name, receipt, expected_etag=snapshot.etag)
        assert materializer.reader.verify(receipt)
        forged.append(True)

    worker, materializer, fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock, fault=alter_product
    )
    target.update(materializer=materializer, fabric=fabric)
    assert worker.run_once(limit=1)["failed"] == 1
    assert forged
    assert publication.read_pointer().pointer is None


def test_receipt_projection_rejects_malformed_metadata(tmp_path, monkeypatch):
    clock, ingestion, dispatches, _ = _produce(tmp_path, monkeypatch)
    worker, materializer, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(limit=1)["succeeded"] == 1
    generation = publication.read_pointer().pointer.active_generation
    receipt = materializer.receipts.latest(generation)
    staged = materializer._staged(generation)
    auth = materializer._authorization(generation, staged, mode="restore")
    materializer._verify_receipt_projection(receipt, staged, auth)

    cases = [copy.deepcopy(receipt) for _ in range(7)]
    cases[0].pop("entity_hash")
    cases[1]["products"]["ontology_entities"]["rows"] = True
    cases[2]["products"]["ontology_entities"]["rows"] = float(
        receipt["products"]["ontology_entities"]["rows"]
    )
    cases[3]["products"]["ontology_entities"]["version"] = -1
    cases[4]["products"]["ontology_entities"]["version"] = False
    cases[5]["products"]["unexpected"] = {"rows": 0, "version": 0, "hash": "x"}
    cases[6]["catalog_hash"] = "0" * 64
    for damaged in cases:
        with pytest.raises(
            PublicationSafetyError, match="product_receipt_disagrees_with_candidate"
        ):
            materializer._verify_receipt_projection(damaged, staged, auth)


def test_incomplete_receipt_cannot_complete_after_pointer_commit_restart(
    tmp_path, monkeypatch
):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    generation = dispatch["candidate"]["generation_id"]

    class SimulatedCrash(BaseException):
        pass

    def crash(point):
        if point == "after_pointer_commit":
            raise SimulatedCrash()

    worker, materializer, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock, fault=crash
    )
    try:
        with pytest.raises(SimulatedCrash):
            worker.run_once(limit=1)
    finally:
        materializer.release()
    pointer = publication.read_pointer()
    assert pointer.pointer.active_generation == generation

    documents = OneLakeDocumentStore(str(tmp_path / "publication"))
    name = f"maintenance/products/{generation}/00000001.json"
    snapshot = documents.read_snapshot(name)
    receipt = copy.deepcopy(snapshot.payload)
    product = next(
        key for key, details in receipt["products"].items()
        if key.startswith("ontology_rel_") and details["rows"]
    )
    receipt["products"].pop(product)
    receipt.pop("receipt_digest")
    receipt["receipt_digest"] = _hash(receipt)
    documents.replace_if_match(name, receipt, expected_etag=snapshot.etag)
    assert materializer.reader.verify(receipt)

    clock[0] += timedelta(seconds=61)
    restarted, _, _, _ = _local_worker(tmp_path, ingestion, dispatches, clock)
    result = restarted.run_once(limit=1)
    assert result["failed"] == 1 and result["succeeded"] == 0
    assert publication.read_pointer() == pointer
    assert materializer.journal.read()["phase"] != "post_verified"


def test_incomplete_retained_receipt_blocks_physical_recovery(tmp_path, monkeypatch):
    clock, ingestion, dispatches, _ = _produce(tmp_path, monkeypatch)
    worker, _, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(limit=1)["succeeded"] == 1
    pointer = publication.read_pointer()
    generation = pointer.pointer.active_generation
    documents = OneLakeDocumentStore(str(tmp_path / "publication"))
    name = f"maintenance/products/{generation}/00000001.json"
    snapshot = documents.read_snapshot(name)
    receipt = copy.deepcopy(snapshot.payload)
    product = next(
        key for key, details in receipt["products"].items()
        if key.startswith("ontology_rel_") and details["rows"]
    )
    receipt["products"].pop(product)
    receipt.pop("receipt_digest")
    receipt["receipt_digest"] = _hash(receipt)
    documents.replace_if_match(name, receipt, expected_etag=snapshot.etag)

    writes = []
    _, recovered, _, _ = _local_worker(
        tmp_path, ingestion, dispatches, clock,
        fault=lambda point: writes.append(point) if point == "restore_write" else None,
    )
    recovered.bind(
        owner_id="recovery", fence=pointer.pointer.fence + 1,
        predecessor=generation, pointer_etag=pointer.etag,
    )
    try:
        with pytest.raises(MaterializationCritical, match="recovery_failed"):
            recovered.recover_physical(reason="test_corrupt_retained_receipt")
    finally:
        recovered.release()
    assert not writes
    assert recovered.has_open_critical()
    assert publication.read_pointer() == pointer


@pytest.mark.parametrize("missing", ["predecessor", "rollback_fence"])
def test_unavailable_automatic_rollback_quarantines_and_releases(missing):
    events = []
    materializer = SimpleNamespace(
        quarantine=lambda reason: events.append(("quarantine", reason)),
        release=lambda: events.append(("release",)),
    )
    publisher = object.__new__(OntologyGenerationPublisher)
    with pytest.raises(PostCheckRollbackError, match="critical_rollback_failed"):
        publisher._automatic_rollback(
            promoted=SimpleNamespace(pointer=None),
            predecessor=None if missing == "predecessor" else "predecessor",
            publisher_identity="publisher",
            owner_id="worker",
            rollback_fence_allocator=(lambda: 2) if missing == "predecessor" else None,
            post_consumer_check=None,
            step_recorder=None,
            failed_checks={"export": False},
            cancellation_check=lambda: False,
            lease_guard=lambda: None,
            materializer=materializer,
        )
    assert events == [
        ("quarantine", "rollback_pointer_or_consumer_uncertain"),
        ("release",),
    ]


def test_unavailable_rollback_releases_lock_if_quarantine_write_fails():
    events = []

    def fail_quarantine(reason):
        events.append(("quarantine", reason))
        raise OSError("journal unavailable")

    materializer = SimpleNamespace(
        quarantine=fail_quarantine,
        release=lambda: events.append(("release",)),
    )
    publisher = object.__new__(OntologyGenerationPublisher)
    with pytest.raises(PostCheckRollbackError, match="critical_rollback_failed") as error:
        publisher._automatic_rollback(
            promoted=SimpleNamespace(pointer=None),
            predecessor=None,
            publisher_identity="publisher",
            owner_id="worker",
            rollback_fence_allocator=lambda: 2,
            post_consumer_check=None,
            step_recorder=None,
            failed_checks={"export": False},
            cancellation_check=lambda: False,
            lease_guard=lambda: None,
            materializer=materializer,
        )
    assert isinstance(error.value.__cause__, OSError)
    assert events == [
        ("quarantine", "rollback_pointer_or_consumer_uncertain"),
        ("release",),
    ]


def test_failed_physical_rollback_is_recorded_before_quarantine():
    events = []
    records = []

    def fail_recovery(**_kwargs):
        events.append(("recover",))
        raise OSError("physical recovery unavailable")

    materializer = SimpleNamespace(
        recover_physical=fail_recovery,
        quarantine=lambda reason: events.append(("quarantine", reason)),
        release=lambda: events.append(("release",)),
    )
    publisher = object.__new__(OntologyGenerationPublisher)
    publisher._storage = SimpleNamespace(read_generation=lambda _generation: {})
    with pytest.raises(PostCheckRollbackError, match="critical_rollback_failed") as error:
        publisher._automatic_rollback(
            promoted=SimpleNamespace(pointer=None),
            predecessor="predecessor",
            publisher_identity="publisher",
            owner_id="worker",
            rollback_fence_allocator=lambda: 2,
            post_consumer_check=None,
            step_recorder=lambda step, receipt: records.append((step, receipt)),
            failed_checks={"export": False},
            cancellation_check=lambda: False,
            lease_guard=lambda: None,
            materializer=materializer,
        )
    assert isinstance(error.value.__cause__, OSError)
    assert records[-1][1]["recovery_state"] == "unconfirmed"
    assert records[-1][1]["recovery_error_class"] == "OSError"
    assert events == [
        ("recover",),
        ("recover",),
        ("quarantine", "rollback_pointer_or_consumer_uncertain"),
        ("release",),
    ]


def test_rollback_records_each_recovery_and_cleanup_failure():
    events = []
    records = []

    def fail_recovery(**_kwargs):
        events.append("recover")
        raise OSError("physical recovery unavailable")

    def fail_quarantine(_reason):
        events.append("quarantine")
        raise ValueError("journal unavailable")

    def fail_release():
        events.append("release")
        raise RuntimeError("lease release unavailable")

    materializer = SimpleNamespace(
        recover_physical=fail_recovery,
        quarantine=fail_quarantine,
        release=fail_release,
    )
    publisher = object.__new__(OntologyGenerationPublisher)
    publisher._storage = SimpleNamespace(read_generation=lambda _generation: {})
    with pytest.raises(PostCheckRollbackError, match="critical_rollback_failed") as error:
        publisher._automatic_rollback(
            promoted=SimpleNamespace(pointer=None),
            predecessor="predecessor",
            publisher_identity="publisher",
            owner_id="worker",
            rollback_fence_allocator=lambda: 2,
            post_consumer_check=None,
            step_recorder=lambda step, receipt: records.append((step, receipt)),
            failed_checks={"export": False},
            cancellation_check=lambda: False,
            lease_guard=lambda: None,
            materializer=materializer,
        )
    details = error.value.failure_details
    assert details["recovery_error_class"] == "OSError"
    assert details["quarantine_error_class"] == "ValueError"
    assert details["cleanup_error_class"] == "RuntimeError"
    assert details["cleanup_state"] == "unconfirmed"
    assert records[-1][1] == {
        "status": "critical_rollback_failed",
        "failed_generation": "",
        "restored_generation": "predecessor",
        "failed_consumer_hash": _hash({"export": False}),
        **details,
    }
    assert events == ["recover", "recover", "quarantine", "release"]


def test_malformed_predecessor_still_quarantines_and_releases():
    events = []
    records = []
    materializer = SimpleNamespace(
        recover_physical=lambda **_kwargs: events.append(("recover",)),
        quarantine=lambda reason: events.append(("quarantine", reason)),
        release=lambda: events.append(("release",)),
        assert_restore_authorized=lambda: None,
    )
    publisher = object.__new__(OntologyGenerationPublisher)
    publisher._storage = SimpleNamespace(read_generation=lambda _generation: {"manifest": {}})
    with pytest.raises(PostCheckRollbackError, match="critical_rollback_failed") as error:
        publisher._automatic_rollback(
            promoted=SimpleNamespace(pointer=None),
            predecessor="predecessor",
            publisher_identity="publisher",
            owner_id="worker",
            rollback_fence_allocator=lambda: 2,
            post_consumer_check=None,
            step_recorder=lambda step, receipt: records.append((step, receipt)),
            failed_checks={"export": False},
            cancellation_check=lambda: False,
            lease_guard=lambda: None,
            materializer=materializer,
        )
    assert isinstance(error.value.__cause__, KeyError)
    assert records[-1][1]["rollback_error_class"] == "KeyError"
    assert events == [
        ("recover",),
        ("recover",),
        ("quarantine", "rollback_pointer_or_consumer_uncertain"),
        ("release",),
    ]


def test_restored_pointer_release_failure_remains_terminal():
    events = []
    records = []

    def fail_release():
        events.append(("release",))
        raise OSError("lease release unavailable")

    materializer = SimpleNamespace(
        recover_physical=lambda **_kwargs: events.append(("recover",)),
        record_restore_pointer=lambda: events.append(("pointer",)),
        mark_recovery=lambda **_kwargs: events.append(("verified",)),
        assert_restore_authorized=lambda: None,
        release=fail_release,
    )
    publisher = object.__new__(OntologyGenerationPublisher)
    publisher._storage = SimpleNamespace(
        read_generation=lambda _generation: {"manifest": {"source_generation": "source"}}
    )
    publisher.rollback = lambda **_kwargs: SimpleNamespace(etag="restored")
    promoted = SimpleNamespace(
        pointer=SimpleNamespace(
            active_generation="candidate", fence=1,
            owner_id="worker", source_generation="source",
        ),
        etag="promoted",
    )
    with pytest.raises(PostCheckRollbackError, match="post_check_failed_rolled_back") as error:
        publisher._automatic_rollback(
            promoted=promoted,
            predecessor="predecessor",
            publisher_identity="publisher",
            owner_id="worker",
            rollback_fence_allocator=lambda: 2,
            post_consumer_check=lambda _generation: dict.fromkeys(CONSUMER_FAMILIES, True),
            step_recorder=lambda step, receipt: records.append((step, receipt)),
            failed_checks={"export": False},
            cancellation_check=lambda: False,
            lease_guard=lambda: None,
            materializer=materializer,
        )
    assert isinstance(error.value.__cause__, OSError)
    assert error.value.failure_details["cleanup_error_class"] == "OSError"
    assert error.value.failure_details["cleanup_state"] == "unconfirmed"
    assert records[-1][1]["status"] == "post_check_failed_rolled_back"
    assert events == [("recover",), ("pointer",), ("verified",), ("release",)]


def test_resumed_post_check_receipt_failure_still_quarantines():
    events = []
    records = []
    pointer = SimpleNamespace(
        pointer=SimpleNamespace(active_generation="candidate", prior_generation=None),
        etag="promoted",
    )
    publisher = object.__new__(OntologyGenerationPublisher)
    publisher._storage = SimpleNamespace(read_pointer=lambda: pointer)
    materializer = SimpleNamespace(
        quarantine=lambda reason: events.append(("quarantine", reason)),
        release=lambda: events.append(("release",)),
    )

    def record(step, receipt):
        if step == "post_check":
            raise OSError("post-check receipt unavailable")
        records.append((step, receipt))

    with pytest.raises(PostCheckRollbackError, match="critical_rollback_failed") as error:
        publisher.resume_committed(
            generation_id="candidate",
            source_generation="source",
            content_hash="content",
            materializer=materializer,
            post_consumer_check=lambda _generation: {
                family: family != "export" for family in CONSUMER_FAMILIES
            },
            publisher_identity="publisher",
            owner_id="worker",
            rollback_fence_allocator=lambda: 2,
            cancellation_check=lambda: False,
            lease_guard=lambda: None,
            step_recorder=record,
        )
    assert isinstance(error.value.__cause__, OSError)
    assert records[-1][1]["post_check_receipt_error_class"] == "OSError"
    assert events == [
        ("quarantine", "rollback_pointer_or_consumer_uncertain"),
        ("release",),
    ]


def test_resumed_passing_check_receipt_failure_does_not_complete():
    completed = []
    pointer = SimpleNamespace(
        pointer=SimpleNamespace(active_generation="candidate", prior_generation=None),
        etag="promoted",
    )
    publisher = object.__new__(OntologyGenerationPublisher)
    publisher._storage = SimpleNamespace(read_pointer=lambda: pointer)
    materializer = SimpleNamespace(complete=lambda: completed.append(True))

    def fail_record(_step, _receipt):
        raise OSError("post-check receipt unavailable")

    with pytest.raises(OSError, match="post-check receipt unavailable"):
        publisher.resume_committed(
            generation_id="candidate",
            source_generation="source",
            content_hash="content",
            materializer=materializer,
            post_consumer_check=lambda _generation: dict.fromkeys(CONSUMER_FAMILIES, True),
            publisher_identity="publisher",
            owner_id="worker",
            rollback_fence_allocator=lambda: 2,
            cancellation_check=lambda: False,
            lease_guard=lambda: None,
            step_recorder=fail_record,
        )
    assert not completed


def test_resumed_post_check_release_failure_remains_terminal(tmp_path, monkeypatch):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)

    class SimulatedCrash(BaseException):
        pass

    def crash_after_commit(point):
        if point == "after_pointer_commit":
            raise SimulatedCrash()

    worker, _, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock, fault=crash_after_commit
    )
    with pytest.raises(SimulatedCrash):
        worker.run_once(limit=1)
    clock[0] += timedelta(seconds=61)
    restarted, materializer, _, _ = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    observe = restarted._consumer_check

    def reject_post(stage, generation):
        result = dict(observe(stage, generation))
        if stage == "post":
            result["export"] = False
        return result

    def fail_release():
        raise OSError("lease release unavailable")

    restarted._consumer_check = reject_post
    with monkeypatch.context() as patch:
        patch.setattr(materializer.lease, "release", fail_release)
        assert restarted.run_once(limit=1)["failed"] == 1
        failed = dispatches.publisher().get_publish(dispatch["dispatch_id"])
        assert failed["status"] == "failed"
        assert failed["reason_code"] == "critical_rollback_failed"
        assert failed["terminal_receipt"]["cleanup_error_class"] == "OSError"
        assert materializer.journal.read()["phase"] == "critical"
        assert materializer._sync_context is None
    materializer.release()
    assert publication.read_pointer().pointer.active_generation == dispatch["candidate"]["generation_id"]


def test_resumed_recovery_release_failure_preserves_terminal_outcome():
    def fail_release():
        raise OSError("lease release unavailable")

    materializer = SimpleNamespace(
        journal=SimpleNamespace(read=lambda: {
            "recovery_intent": {"target_generation": "predecessor"},
            "operation": {"generation_id": "candidate"},
        }),
        recover_physical=lambda **_kwargs: None,
        mark_recovery=lambda **_kwargs: None,
        release=fail_release,
    )
    publisher = object.__new__(OntologyGenerationPublisher)
    publisher._storage = SimpleNamespace(
        read_pointer=lambda: SimpleNamespace(
            pointer=SimpleNamespace(active_generation="predecessor")
        )
    )
    with pytest.raises(PostCheckRollbackError, match="post_check_failed_rolled_back") as error:
        publisher.resume_recovery(
            materializer=materializer,
            publisher_identity="publisher",
            owner_id="worker",
            rollback_fence_allocator=lambda: 2,
            post_consumer_check=lambda _generation: dict.fromkeys(CONSUMER_FAMILIES, True),
        )
    assert isinstance(error.value.__cause__, OSError)
    assert error.value.failure_details["cleanup_error_class"] == "OSError"
    assert error.value.failure_details["cleanup_state"] == "unconfirmed"


def test_local_release_unlocks_if_durable_lease_release_fails(tmp_path, monkeypatch):
    clock, ingestion, dispatches, _ = _produce(tmp_path, monkeypatch)
    _, materializer, fabric, _ = _local_worker(tmp_path, ingestion, dispatches, clock)
    materializer.bind(
        owner_id="worker", fence=1, predecessor=None, pointer_etag=None
    )
    materializer._acquire()
    materializer._mutation_lock.acquire()

    def fail_release():
        raise OSError("lease release unavailable")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(materializer.lease, "release", fail_release)
            with pytest.raises(OSError, match="lease release unavailable"):
                materializer.release()
            assert materializer._mutation_lock._handle is None
            with fabric.onelake.sync_lock():
                pass
    finally:
        materializer.release()


def test_post_check_quarantine_failure_is_terminal(tmp_path, monkeypatch):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    worker, materializer, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    observe = worker._consumer_check

    def reject_post(stage, generation):
        result = dict(observe(stage, generation))
        if stage == "post":
            result["export"] = False
        return result

    def fail_quarantine(_reason):
        raise OSError("journal unavailable")

    worker._consumer_check = reject_post
    monkeypatch.setattr(materializer, "quarantine", fail_quarantine)
    assert worker.run_once(limit=1)["failed"] == 1
    failed = dispatches.publisher().get_publish(dispatch["dispatch_id"])
    assert failed["status"] == "failed"
    assert failed["reason_code"] == "critical_rollback_failed"
    assert any(
        receipt.get("step") == "automatic_rollback"
        and receipt.get("recovery_state") == "unconfirmed"
        and receipt.get("recovery_error_class") == "OSError"
        for receipt in failed["receipts"]
    )
    assert publication.read_pointer().pointer.active_generation == dispatch["candidate"]["generation_id"]
    assert materializer._sync_context is None


def test_post_check_rollback_receipt_failure_is_terminal(tmp_path, monkeypatch):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    worker, materializer, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    observe = worker._consumer_check
    record_step = worker._dispatches.record_step_receipt

    def reject_post(stage, generation):
        result = dict(observe(stage, generation))
        if stage == "post":
            result["export"] = False
        return result

    def fail_quarantine(_reason):
        raise OSError("journal unavailable")

    def fail_rollback_receipt(*args, **kwargs):
        if kwargs["step"] == "automatic_rollback":
            raise OSError("rollback receipt unavailable")
        return record_step(*args, **kwargs)

    worker._consumer_check = reject_post
    monkeypatch.setattr(materializer, "quarantine", fail_quarantine)
    monkeypatch.setattr(worker._dispatches, "record_step_receipt", fail_rollback_receipt)
    assert worker.run_once(limit=1)["failed"] == 1
    failed = dispatches.publisher().get_publish(dispatch["dispatch_id"])
    assert failed["status"] == "failed"
    assert failed["reason_code"] == "critical_rollback_failed"
    assert failed["terminal_receipt"]["recovery_error_class"] == "OSError"
    assert failed["terminal_receipt"]["rollback_receipt_error_class"] == "OSError"
    assert publication.read_pointer().pointer.active_generation == dispatch["candidate"]["generation_id"]
    assert materializer._sync_context is None


def test_post_check_receipt_failure_still_quarantines(tmp_path, monkeypatch):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    worker, materializer, _, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    observe = worker._consumer_check
    record_step = worker._dispatches.record_step_receipt

    def reject_post(stage, generation):
        result = dict(observe(stage, generation))
        if stage == "post":
            result["export"] = False
        return result

    def fail_post_check_receipt(*args, **kwargs):
        if kwargs["step"] == "post_check":
            raise OSError("post-check receipt unavailable")
        return record_step(*args, **kwargs)

    worker._consumer_check = reject_post
    monkeypatch.setattr(worker._dispatches, "record_step_receipt", fail_post_check_receipt)
    assert worker.run_once(limit=1)["failed"] == 1
    failed = dispatches.publisher().get_publish(dispatch["dispatch_id"])
    assert failed["status"] == "failed"
    assert failed["reason_code"] == "critical_rollback_failed"
    assert failed["terminal_receipt"]["post_check_receipt_error_class"] == "OSError"
    assert materializer.journal.read()["phase"] == "critical"
    assert publication.read_pointer().pointer.active_generation == dispatch["candidate"]["generation_id"]
    assert materializer._sync_context is None


def test_initial_post_check_failure_quarantines_and_releases_lock(tmp_path, monkeypatch):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    target = {}

    def corrupt_catalog(point):
        if point == "after_pointer_commit":
            target["fabric"].onelake.write_json(
                "ontology/metadata/catalog.json", {"invalid": True}
            )

    worker, materializer, fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock, fault=corrupt_catalog
    )
    target["fabric"] = fabric
    try:
        assert worker.run_once(limit=1)["failed"] == 1
        pointer = publication.read_pointer()
        assert pointer.pointer.active_generation == dispatch["candidate"]["generation_id"]
        journal = materializer.journal.read()
        assert journal["phase"] == "critical"
        assert journal["critical_reason"] == "rollback_pointer_or_consumer_uncertain"
        assert materializer._sync_context is None
        with fabric.onelake.sync_lock():
            pass

        _, restarted, _, _ = _local_worker(tmp_path, ingestion, dispatches, clock)
        restarted.bind(
            owner_id="restart",
            fence=pointer.pointer.fence + 1,
            predecessor=None,
            pointer_etag=pointer.etag,
        )
        try:
            with pytest.raises(MaterializationCritical, match="explicit_reconciliation"):
                restarted.reconcile()
        finally:
            restarted.release()
        assert publication.read_pointer() == pointer
    finally:
        materializer.release()


def test_receipt_tampering_is_rejected_by_pinned_reader(tmp_path, monkeypatch):
    clock, ingestion, dispatches, _ = _produce(tmp_path, monkeypatch)
    worker, materializer, _, publication = _local_worker(tmp_path, ingestion, dispatches, clock)
    assert worker.run_once(limit=1)["succeeded"] == 1
    generation = publication.read_pointer().pointer.active_generation
    documents = OneLakeDocumentStore(str(tmp_path / "publication"))
    name = f"maintenance/products/{generation}/00000001.json"
    snapshot = documents.read_snapshot(name)
    corrupted = dict(snapshot.payload)
    corrupted["content_hash"] = "0" * 64
    documents.replace_if_match(name, corrupted, expected_etag=snapshot.etag)

    with pytest.raises(PublicationSafetyError, match="product_receipt_tampered"):
        materializer.reader.read_ontology()
