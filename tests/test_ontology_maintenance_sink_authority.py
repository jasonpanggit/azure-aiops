"""Narrow offline proofs for maintenance sink exclusion and restore authority."""

# ruff: noqa: F401,F811  (imported fixture symbols are discovered by pytest)

from __future__ import annotations

import copy
import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from fabric.auth import FabricAuthConfig
from fabric.config import FabricRuntimeConfig
from fabric.data_quality import DataQualityValidator
from fabric.schema_registry import schema_for
from fabric.sync_service import FabricSyncService, ontology_generation_products
from ontology.entity_builder import scoped_semantic_id
from ontology_discovery.maintenance_admission import (
    MaintenanceAuthorizer,
    vocabulary_fingerprint,
)
from ontology_discovery.maintenance_materialization import (
    CandidateGenerationMaterializer,
    MaintenanceOwnershipLost,
)
from ontology_discovery.maintenance_relationships import FirstAdmissionLedger
from ontology_discovery.maintenance_release import MaintenanceDenied
from ontology_discovery.publisher import PublicationSafetyError
from ontology_discovery.publisher_cli import (
    MaintenanceRuntimeBindings,
    PublisherRuntimeConfig,
    build_publisher_runtime,
)
from storage.datasets import DatasetStore, GenerationPointerConditions
from storage.delta_writer import DeltaWriteMode, DeltaWriter
from storage.onelake_documents import OneLakeDocumentStore
from storage.onelake_writer import OneLakeWriter
from tests.test_ontology_maintenance_admission import (
    CONNECTION,
    NOW,
    Authority,
    Env,
    authority,
    inventory_datasets,
    maintenance_for,
    seed_reviewed_proposals,
)
from tests.test_ontology_maintenance_materialization import Real
from tests.test_ontology_maintenance_publication import active, dispatched


def _bind_authority_target(authority: Authority, *, workspace="workspace", item="lakehouse"):
    payload = authority.payload()
    payload["release"].update(
        workspace_id=workspace,
        item_id=item,
        definition_fingerprint=vocabulary_fingerprint(),
    )
    authority.set_policy(payload)
    return {
        "tenant_id": "tenant-1",
        "subscription_id": "sub-1",
        "connection_id": "offline-connection",
        "workspace_id": workspace,
        "item_id": item,
        "definition_fingerprint": vocabulary_fingerprint(),
    }


def _signed_restore_authorizer(authority, target, *, generation="generation-old", content="sha256:content-old", authorization="sha256:authorized-old"):
    payload = authority.payload()
    release = payload["release"]
    release.update(
        tenant_id=target["tenant_id"],
        subscription_id=target["subscription_id"],
        connection_id=target["connection_id"],
        workspace_id=target["workspace_id"],
        item_id=target["item_id"],
        definition_fingerprint=target["definition_fingerprint"],
        operations=["restore"],
    )
    signed_target = {
        **target,
        "generation_id": generation,
        "content_hash": content,
        "definition_fingerprint": target["definition_fingerprint"],
        "authorization_digest": authorization,
    }
    release["restore_target"] = signed_target
    authority.set_policy(payload)
    return (
        MaintenanceAuthorizer(reader=authority.reader(), store=object()),
        signed_target,
    )


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("tenant_id", "tenant-other"),
        ("subscription_id", "subscription-other"),
        ("connection_id", "connection-other"),
        ("workspace_id", "workspace-other"),
        ("item_id", "item-other"),
        ("content_hash", "sha256:other-content"),
        ("generation_id", "generation-other"),
        ("definition_fingerprint", "sha256:other-definition"),
    ],
)
def test_signed_restore_authority_rejects_wrong_target_and_retained_content(
    authority: Authority, field, replacement
):
    target = _bind_authority_target(authority)
    authorizer, signed_target = _signed_restore_authorizer(authority, target)
    expected = dict(signed_target)
    expected[field] = replacement
    with pytest.raises(MaintenanceDenied):
        authorizer.authorize_restore(expected_target=expected)


def test_restore_authority_is_refreshed_and_revocation_denies_next_physical_write(
    tmp_path, authority: Authority
):
    target = _bind_authority_target(authority)
    authorizer, signed_target = _signed_restore_authorizer(authority, target)
    source = tmp_path / "source"
    source.mkdir()
    delta = DeltaWriter()
    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "lake")
    service = FabricSyncService(
        source_root=source,
        onelake=onelake,
        delta_writer=delta,
        validator=DataQualityValidator(),
    )
    storage = DatasetStore(tmp_path / "publication").authoritative_publisher(
        publisher_identity="publisher-uai",
        approved_publisher_identity="publisher-uai",
    )
    documents = OneLakeDocumentStore(str(tmp_path / "publication"))

    def revoke_second_write(point):
        if point == "before_table_write:2":
            authority.control["kill"] = True

    materializer = CandidateGenerationMaterializer(
        storage=storage,
        documents=documents,
        service=service,
        authorizer=authorizer,
        target_id="local-target",
        clock=lambda: NOW,
        expected_target=target,
        definition_fingerprint=vocabulary_fingerprint,
        fault=revoke_second_write,
    )
    materializer.bind(owner_id="restore-worker", fence=1, predecessor=None, pointer_etag=None)
    materializer._acquire()
    materializer._restore_expected = signed_target
    materializer._restore_pointer = (None, None)
    rows = inventory_datasets()
    expected = ontology_generation_products(
        rows["ontology_entities"],
        rows["ontology_relationships"],
        generation_id=signed_target["generation_id"],
        source_generation="source-old",
        content_hash=signed_target["content_hash"],
        authorization_digest=signed_target["authorization_digest"],
        attestation_digest="sha256:original-attestation",
        validation={"passed": True},
    )
    before = {
        table: delta.version(onelake.table_uri(*table.split("_", 1)))
        for table in expected
    }
    try:
        with pytest.raises(MaintenanceDenied):
            service.materialize_ontology_generation(
                entities=rows["ontology_entities"],
                relationships=rows["ontology_relationships"],
                generation_id=signed_target["generation_id"],
                source_generation="source-old",
                content_hash=signed_target["content_hash"],
                authorization_digest=signed_target["authorization_digest"],
                attestation_digest="sha256:original-attestation",
                validation={"passed": True},
                guard=materializer._guard_write,
            )
    finally:
        materializer.release()
    after = {
        table: delta.version(onelake.table_uri(*table.split("_", 1)))
        for table in expected
    }
    assert sum(before[name] != after[name] for name in expected) == 1
    assert authority.control["kill"] is True


def test_remote_sink_cannot_be_mistaken_for_a_qualified_local_mutation_lock(tmp_path):
    with pytest.raises(PublicationSafetyError, match="remote_mutation_lock_unqualified"):
        CandidateGenerationMaterializer(
            storage=object(),
            documents=object(),
            service=SimpleNamespace(onelake=SimpleNamespace(local_root=None)),
            authorizer=None,
            target_id="remote-target",
            clock=lambda: NOW,
            expected_target={},
        )


def test_local_target_lock_serializes_inflight_delta_write_before_new_winner(
    tmp_path,
):
    """The old sink commit finishes before the new owner can write/promote."""
    root = tmp_path / "local-lake"
    source = tmp_path / "source"
    source.mkdir()
    publication = DatasetStore(tmp_path / "publication").authoritative_publisher(
        publisher_identity="publisher-uai",
        approved_publisher_identity="publisher-uai",
    )
    publication.stage_generation(
        "winner",
        manifest={"generation_id": "winner", "complete": True},
        entities=[],
        relationships=[],
        lineage={},
        validation={},
        compatibility={},
    )
    docs = OneLakeDocumentStore(str(tmp_path / "publication"))
    now = [NOW]
    target = {
        "tenant_id": "tenant-1",
        "subscription_id": "sub-1",
        "connection_id": "offline-connection",
        "workspace_id": "workspace",
        "item_id": "lakehouse",
        "definition_fingerprint": vocabulary_fingerprint(),
    }

    def materializer(owner, fence):
        service = FabricSyncService(
            source_root=source,
            onelake=OneLakeWriter("workspace", "lakehouse", local_root=root),
            delta_writer=DeltaWriter(),
            validator=DataQualityValidator(),
        )
        item = CandidateGenerationMaterializer(
            storage=publication,
            documents=docs,
            service=service,
            authorizer=None,
            target_id="shared-ontology-target",
            clock=lambda: now[0],
            expected_target=target,
            definition_fingerprint=vocabulary_fingerprint,
        )
        item.bind(owner_id=owner, fence=fence, predecessor=None, pointer_etag=None)
        return item

    old, new = materializer("old-holder", 1), materializer("new-holder", 2)
    old._acquire()
    old._mutation_lock.acquire()
    old.lease.assert_held()
    uri = old._service.onelake.table_uri("ontology", "entities")
    stale_row = dict(inventory_datasets()["ontology_entities"][0], name="stale-old")
    winner_row = dict(
        inventory_datasets()["ontology_entities"][0],
        name="new-winner",
        change_version="winner-version",
    )
    paused = threading.Event()
    resume = threading.Event()
    new_started = threading.Event()
    errors = []

    def old_sink_write():
        try:
            old.lease.assert_held()  # the real scheduling gap: guard already passed
            paused.set()
            assert resume.wait(10)
            old._service.delta.write(
                uri, [stale_row], mode=DeltaWriteMode.OVERWRITE,
                schema=schema_for("ontology_entities"),
            )
            with pytest.raises(MaintenanceOwnershipLost):
                old.lease.assert_held()
            old.release()
        except Exception as exc:  # noqa: BLE001 - propagate worker-thread errors
            errors.append(exc)

    def new_owner():
        try:
            new_started.set()
            new._acquire()
            new._mutation_lock.acquire()  # same OS lock blocks until old sink exits
            new.lease.assert_held()
            new._service.delta.write(
                uri, [winner_row], mode=DeltaWriteMode.OVERWRITE,
                schema=schema_for("ontology_entities"),
            )
            pointer = publication.read_pointer()
            publication.conditional_promote(
                generation_id="winner",
                source_generation="source-winner",
                owner_id="new-holder",
                fence=2,
                conditions=GenerationPointerConditions.from_snapshot(pointer),
            )
            new.release()
        except Exception as exc:  # noqa: BLE001 - propagate worker-thread errors
            errors.append(exc)

    old_thread = threading.Thread(target=old_sink_write)
    old_thread.start()
    assert paused.wait(10)
    now[0] += timedelta(minutes=6)
    new_thread = threading.Thread(target=new_owner)
    new_thread.start()
    assert new_started.wait(10)
    # The successor owns a newer lease, but cannot mutate the physical sink
    # until the in-flight predecessor write has completed and released flock.
    resume.set()
    old_thread.join(10)
    new_thread.join(10)
    assert not old_thread.is_alive() and not new_thread.is_alive()
    assert not errors
    assert publication.read_pointer().pointer.active_generation == "winner"
    assert new._service.delta.read(uri)[0]["name"] == "new-winner"


def test_builder_blocks_unverified_maintenance_source_before_claim(
    tmp_path, monkeypatch, authority: Authority, caplog
):
    target = _bind_authority_target(authority)
    env = dispatched(tmp_path, monkeypatch, authority)
    pending = env.published()
    assert len(pending) == 1
    source = tmp_path / "builder-source"
    source.mkdir()
    service = FabricSyncService(
        source_root=source,
        onelake=OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "builder-lake"),
        delta_writer=DeltaWriter(),
        validator=DataQualityValidator(),
    )

    import ontology_discovery.publisher_cli as cli

    runtime_config = FabricRuntimeConfig(
        auth=FabricAuthConfig(mode="managed_identity", managed_identity_client_id="publisher-uai"),
        source_data_root=source,
        workspace_id="workspace",
        lakehouse_id="lakehouse",
        local_onelake_root=tmp_path / "builder-lake",
    )
    monkeypatch.setattr(
        FabricRuntimeConfig,
        "load",
        classmethod(lambda _cls, _path: runtime_config),
    )
    monkeypatch.setattr(cli, "build_runtime", lambda _config: SimpleNamespace(service=service))
    authorizer = MaintenanceAuthorizer(
        reader=authority.reader(),
        store=env.store,
        trusted_records=Real(
            tmp_path,
            env,
            authority,
        ).authorizer._trusted,
    )
    publication_root = tmp_path / "builder-publication"
    roots = {
        "connection": str(tmp_path / "builder-connections"),
        "command": str(tmp_path / "builder-commands"),
        "dispatch": str(env.dispatch_path),
        "publication": str(publication_root),
    }
    bindings = MaintenanceRuntimeBindings(
        authorizer=authorizer,
        definition_fingerprint=vocabulary_fingerprint,
        expected_target=target,
    )
    worker, _intake = build_publisher_runtime(
        PublisherRuntimeConfig(
            roots=roots,
            fabric_config=str(tmp_path / "unused-fabric-config.yaml"),
            publisher_client_id="publisher-uai",
            runtime_mode="local",
            capabilities={},
        ),
        maintenance=bindings,
    )
    result = worker.run_once(now=datetime.now(UTC), limit=1)
    assert result == {
        "selected": 1,
        "succeeded": 0,
        "failed": 0,
        "contended": 0,
        "blocked": 1,
    }
    assert "reason_code=source_bound_candidate_materializer_required" in caplog.text
    assert env.published() == pending
    storage = DatasetStore(publication_root).authoritative_publisher(
        publisher_identity="publisher-uai",
        approved_publisher_identity="publisher-uai",
    )
    assert active(storage) is None
    assert not (tmp_path / "builder-lake" / "Tables").exists()


def _persisted_source_runtime(
    tmp_path, monkeypatch, authority, *,
    fault=None, target_updates=None, explicit_source_root="", overlap_command=False,
):
    """Run synthetic provider observations through the actual local ingestion store."""
    import ontology_discovery.publisher_cli as cli
    import ontology_discovery.runtime as discovery
    import tests.test_ontology_inventory_coverage as inventory_fixture
    import tests.test_ontology_maintenance_admission as maintenance_fixture

    target = _bind_authority_target(authority)
    if target_updates:
        target.update(target_updates)
    monkeypatch.setattr(inventory_fixture, "CONNECTION", CONNECTION)
    front = "/subscriptions/sub-1/providers/x/a/f"
    back = "/subscriptions/sub-1/providers/x/a/b"
    monkeypatch.setattr(maintenance_fixture, "FRONTEND_ASSET", front)
    monkeypatch.setattr(maintenance_fixture, "BACKEND_ASSET", back)
    for symbol, name in (("FRONTEND_APP", "frontend"), ("BACKEND_APP", "backend")):
        monkeypatch.setattr(
            maintenance_fixture,
            symbol,
            scoped_semantic_id("Application", CONNECTION.tenant_id, CONNECTION.subscription_id, name),
        )
    scripted_propose = maintenance_fixture.Curator.propose

    async def propose_matching_pair(curator, run, evidence):
        if any(
            row.get("subject_id") == maintenance_fixture.FRONTEND_APP
            and row.get("predicate") == "depends_on"
            for row in evidence["candidate_pairs"]
        ):
            return await scripted_propose(curator, run, evidence)
        curator.calls += 1
        curator.last_attempt = {
            "agent_version": "1",
            "prompt_hash": maintenance_fixture.PROMPT_HASH,
            "schema_hash": maintenance_fixture.SCHEMA_HASH,
            "model": "gpt-offline",
            "usage": {"input_tokens": 100, "output_tokens": 20},
            "latency_ms": 5,
            "repair_attempt": 0,
            "error": [],
        }
        return {
            "batch_id": evidence["batch_id"],
            "status": "insufficient_evidence",
            "proposals": [],
            "missing_evidence": ["No supported proposal in this batch"],
        }

    monkeypatch.setattr(maintenance_fixture.Curator, "propose", propose_matching_pair)
    source = inventory_fixture.TypedSource(lambda: NOW)
    source.payload = {"resource_containers": source.payload["resource_containers"]}
    source.payload["resources"] = [
        {
            "id": resource_id,
            "name": name,
            "type": "x/a",
            "tenantId": CONNECTION.tenant_id,
            "subscriptionId": CONNECTION.subscription_id,
            "resourceGroup": "apps",
            "location": "eastus",
            "tags": tags,
            "properties": {},
        }
        for resource_id, name, tags in (
            (
                front,
                "front",
                {
                    "AppName": "frontend",
                    "aiops.dependencyResourceIds": json.dumps([back]),
                },
            ),
            (back, "back", {"AppName": "backend"}),
        )
    ]
    source_home = tmp_path / "source-home"
    ingestion = inventory_fixture._service(
        source_home / "connections" / CONNECTION.connection_id,
        source,
        lambda: NOW,
    )
    manifest = ingestion.run()
    pipeline = SimpleNamespace(store=ingestion.store, run=lambda: manifest)
    monkeypatch.setattr(discovery, "build_connection_ingestion", lambda *a, **k: pipeline)
    map_inventory = discovery.InventoryDatasetMapper.load
    kept_ids = {
        front,
        back,
        maintenance_fixture.FRONTEND_APP,
        maintenance_fixture.BACKEND_APP,
    }

    def bounded_inventory(mapper, *args, **kwargs):
        datasets = map_inventory(mapper, *args, **kwargs)
        entities = [
            row for row in datasets["ontology_entities"] if row["resource_id"] in kept_ids
        ]
        relationships = [
            row for row in datasets["ontology_relationships"]
            if row["subject_id"] in kept_ids
            and row["object_id"] in kept_ids
            and row["predicate"] == "member_of"
        ]
        for row in [*entities, *relationships]:
            row["payload_json"] = "{}"
            row["lineage_json"] = "{}"
            if "semantic_metadata_json" in row:
                row["semantic_metadata_json"] = "{}"
        datasets["ontology_entities"] = entities
        datasets["ontology_relationships"] = relationships
        return datasets

    monkeypatch.setattr(discovery.InventoryDatasetMapper, "load", bounded_inventory)
    env = Env(tmp_path, "persisted")
    env.tmp = tmp_path
    seed_reviewed_proposals(tmp_path, monkeypatch, env)
    env.run(env.processor(
        maintenance=maintenance_for(authority),
        ledger=FirstAdmissionLedger(tmp_path / "ledger.json"),
    ))
    pending = env.published()
    assert len(pending) == 1
    assert any(row["source"] == "model" for row in pending[0]["candidate"]["relationships"])

    sink = tmp_path / "persisted-lake"
    service = FabricSyncService(
        source_root=ingestion.config.output_dir,
        onelake=OneLakeWriter("workspace", "lakehouse", local_root=sink),
        delta_writer=DeltaWriter(),
        validator=DataQualityValidator(),
    )
    fabric_config = FabricRuntimeConfig(
        auth=FabricAuthConfig(mode="managed_identity"),
        source_data_root=ingestion.config.output_dir,
        workspace_id="workspace",
        lakehouse_id="lakehouse",
        local_onelake_root=sink,
    )

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz is None else NOW.astimezone(tz)

    monkeypatch.setattr(cli, "datetime", FixedClock)
    monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _path: fabric_config)
    monkeypatch.setattr(cli, "build_runtime", lambda _config: SimpleNamespace(service=service))
    authorizer = MaintenanceAuthorizer(
        reader=authority.reader(),
        store=env.store,
        trusted_records=FirstAdmissionLedger(tmp_path / "ledger.json").reader(),
    )
    config = PublisherRuntimeConfig(
        roots={
            "connection": str(tmp_path / "persisted-connections"),
            "command": str(
                ingestion.config.output_dir
                if overlap_command
                else tmp_path / "persisted-commands"
            ),
            "dispatch": str(env.dispatch_path),
            "publication": str(tmp_path / "persisted-publication"),
        },
        fabric_config=str(tmp_path / "unused.yaml"),
        publisher_client_id="publisher-uai",
        runtime_mode="local",
        capabilities={},
        validation_source_root=explicit_source_root,
        validation_connection_id=CONNECTION.connection_id,
        source_home=str(source_home),
    )
    worker, _intake = build_publisher_runtime(
        config,
        maintenance=MaintenanceRuntimeBindings(
            authorizer=authorizer,
            definition_fingerprint=vocabulary_fingerprint,
            expected_target=target,
            clock=lambda: NOW,
            fault=fault,
        ),
    )
    return env, ingestion, worker, service


def _source_artifact(ingestion, dispatch):
    return (
        Path(ingestion.config.output_dir)
        / "generations"
        / dispatch["candidate"]["source_binding"]["ingestion_generation"]
        / "entities"
        / "CostActual.jsonl"
    )


def test_local_maintenance_publishes_actual_source_bound_candidate(
    tmp_path, monkeypatch, authority
):
    env, _ingestion, worker, _service = _persisted_source_runtime(
        tmp_path, monkeypatch, authority
    )
    dispatch = env.published()[0]
    result = worker.run_once(now=NOW, limit=1)

    assert result["succeeded"] == 1, result
    materializer = worker._materialize
    generation, receipt = materializer.reader.active()
    assert generation == dispatch["candidate"]["generation_id"]
    assert receipt is not None and materializer.reader.verify(receipt)
    staged = worker._publisher._storage.read_generation(generation)
    assert staged["lineage"]["source_binding"] == dispatch["candidate"]["source_binding"]
    _, relationships = materializer.reader.read_ontology()
    assert {row["resource_id"] for row in relationships} == {
        row["resource_id"] for row in dispatch["candidate"]["relationships"]
    }
    assert any(row["source"] == "model" for row in relationships)


def test_local_maintenance_preserves_unbound_legacy_dispatch(
    tmp_path, monkeypatch, authority
):
    env, _ingestion, worker, _service = _persisted_source_runtime(
        tmp_path, monkeypatch, authority
    )
    original = env.published()[0]
    candidate = copy.deepcopy(original["candidate"])
    candidate.pop("source_binding")
    legacy, _created = env.dispatch.create_publish(
        run_id=original["run_id"],
        connection_id=original["connection_id"],
        source_generation_id=original["source_generation_id"],
        candidate=candidate,
        now=NOW - timedelta(seconds=1),
    )

    assert worker.run_once(now=NOW, limit=1)["succeeded"] == 1
    generation, _receipt = worker._materialize.reader.active()
    assert generation == candidate["generation_id"]
    assert next(
        row for row in env.dispatch.list_publish() if row["dispatch_id"] == legacy["dispatch_id"]
    )["status"] == "succeeded"
    staged = worker._publisher._storage.read_generation(generation)
    assert staged["lineage"].get("source_binding") is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tenant_id", "other-tenant"),
        ("subscription_id", "other-subscription"),
        ("connection_id", "other-connection"),
    ],
)
def test_local_maintenance_rejects_source_target_scope_mismatch(
    tmp_path, monkeypatch, authority, caplog, field, value
):
    env, _ingestion, worker, _service = _persisted_source_runtime(
        tmp_path, monkeypatch, authority, target_updates={field: value}
    )
    before = copy.deepcopy(env.published())
    result = worker.run_once(now=NOW, limit=1)

    assert result["blocked"] == 1
    assert "reason_code=ingestion_source_target_conflict" in caplog.text
    assert env.published() == before
    assert worker._publisher._storage.read_pointer().pointer is None


def test_local_maintenance_rejects_conflicting_source_roots(
    tmp_path, monkeypatch, authority
):
    with pytest.raises(PublicationSafetyError, match="local_validation_source_root_mismatch"):
        _persisted_source_runtime(
            tmp_path, monkeypatch, authority,
            explicit_source_root=str(tmp_path / "wrong-source"),
        )


def test_local_maintenance_rejects_source_command_overlap(
    tmp_path, monkeypatch, authority
):
    with pytest.raises(PublicationSafetyError, match="local_validation_roots_overlap"):
        _persisted_source_runtime(tmp_path, monkeypatch, authority, overlap_command=True)


def test_local_maintenance_rejects_wrong_physical_target(
    tmp_path, monkeypatch, authority
):
    with pytest.raises(PublicationSafetyError, match="physical_target_mismatch"):
        _persisted_source_runtime(
            tmp_path, monkeypatch, authority,
            target_updates={"workspace_id": "other-workspace"},
        )


@pytest.mark.parametrize(
    ("damage", "reason"),
    [("missing", "ingestion_artifact_missing"), ("tampered", "ingestion_artifact_invalid")],
)
def test_local_maintenance_refuses_damaged_source_before_claim(
    tmp_path, monkeypatch, authority, caplog, damage, reason
):
    env, ingestion, worker, _service = _persisted_source_runtime(
        tmp_path, monkeypatch, authority
    )
    dispatch = env.published()[0]
    before = copy.deepcopy(dispatch)
    source = _source_artifact(ingestion, dispatch)
    if damage == "missing":
        source.unlink()
    else:
        with source.open("a", encoding="utf-8") as handle:
            handle.write('{"resource_id":"tampered"}\n')

    result = worker.run_once(now=NOW, limit=1)
    assert result["blocked"] == 1
    assert f"reason_code={reason}" in caplog.text
    assert str(source) not in caplog.text
    assert env.published() == [before]
    assert worker._publisher._storage.read_pointer().pointer is None


def test_local_maintenance_rechecks_source_before_promotion(
    tmp_path, monkeypatch, authority
):
    source = []
    tampered = []

    def tamper_after_materialization(point):
        if point == "after_materialized":
            with source[0].open("a", encoding="utf-8") as handle:
                handle.write('{"resource_id":"tampered"}\n')
            tampered.append(True)

    env, ingestion, worker, _service = _persisted_source_runtime(
        tmp_path, monkeypatch, authority, fault=tamper_after_materialization
    )
    source.append(_source_artifact(ingestion, env.published()[0]))
    result = worker.run_once(now=NOW, limit=1)

    assert tampered == [True]
    assert result["succeeded"] == 0
    assert result["failed"] == 1
    assert worker._publisher._storage.read_pointer().pointer is None


def test_local_maintenance_restore_requires_separate_authority_without_source(
    tmp_path, monkeypatch, authority
):
    env, ingestion, worker, service = _persisted_source_runtime(
        tmp_path, monkeypatch, authority
    )
    dispatch = env.published()[0]
    assert worker.run_once(now=NOW, limit=1)["succeeded"] == 1
    materializer = worker._materialize
    generation, receipt = materializer.reader.active()
    staged = worker._publisher._storage.read_generation(generation)
    target = materializer._expected_target
    restore_authorizer, _ = _signed_restore_authorizer(
        authority, target, generation=generation,
        content=staged["manifest"]["content_hash"],
        authorization=receipt["authorization_digest"],
    )
    materializer._authorizer = restore_authorizer
    _source_artifact(ingestion, dispatch).unlink()

    expected_products = materializer.reader.read_ontology()
    service.materialize_ontology_generation(
        entities=[], relationships=[], generation_id="foreign", source_generation="other",
        content_hash="0" * 64, authorization_digest="", attestation_digest="",
        validation={},
    )
    materializer.bind(
        owner_id="restore-test", fence=10_000, predecessor=None, pointer_etag=None
    )
    try:
        outcome = materializer.recover_physical(reason="source_unavailable")
    finally:
        materializer.release()
    assert outcome["target_generation"] == generation
    _, restored = materializer.reader.active()
    assert restored["receipt_digest"] != receipt["receipt_digest"]
    assert materializer.reader.verify(restored)
    assert materializer.reader.read_ontology() == expected_products

    authority.control["kill"] = True
    with pytest.raises(PublicationSafetyError, match="restore_not_authorized"):
        materializer._authorization(generation, staged, mode="restore")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tenant_id", "other-tenant"),
        ("subscription_id", "other-subscription"),
        ("scope", "tenant-1:sub-1:other-connection"),
        ("scope", ""),
        ("scope", None),
    ],
)
def test_maintenance_scope_binding_never_overrides_unverified_scope(field, value):
    from ontology_discovery.runtime import _bind_maintenance_entity_scope

    row = {"tenant_id": "tenant-1", "subscription_id": "sub-1", field: value}
    assert _bind_maintenance_entity_scope(
        row, connection=CONNECTION
    ) == row
