"""Offline Phase 14 publisher-stage authorization tests (real stores/validator)."""

# ruff: noqa: F811  (pytest fixture re-import)

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from ontology.ontology_validator import OntologyValidator
from ontology_discovery.dispatch_store import PublisherDispatchStore
from ontology_discovery.maintenance_admission import (
    MaintenanceAuthorizer,
    vocabulary_fingerprint,
)
from ontology_discovery.maintenance_consumers import (
    CONSUMER_FAMILIES,
    ConsumerObservation,
    MaintenanceConsumerCheck,
)
from ontology_discovery.maintenance_relationships import FirstAdmissionLedger
from ontology_discovery.maintenance_release import MaintenanceDenied
from ontology_discovery.publisher import (
    APPROVED_PUBLICATION_CHECKPOINTS,
    OntologyGenerationPublisher,
    PublicationSafetyError,
)
from ontology_discovery.publisher_worker import PublisherWorker
from storage.datasets import DatasetStore, GenerationPointerConditions
from storage.locking import MonotonicFenceAllocator
from storage.onelake_documents import OneLakeDocumentStore
from tests.test_ontology_maintenance_admission import (  # noqa: F401
    NOW,
    Authority,
    Env,
    authority,
    maintenance_for,
    model_rows,
    patch_inventory,
    seed_reviewed_proposals,
)


class Ports:
    def __init__(self) -> None:
        self.n = 0

    def make(self, family):
        outer = self

        class Port:
            def observe(self, fam, generation_id, stage):
                outer.n += 1
                return ConsumerObservation(
                    family=fam, observer_id=f"obs-{fam}", source_id=f"src-{fam}",
                    capture_id=f"cap-{fam}-{outer.n}", result_hash=f"h-{fam}-{outer.n}",
                    generation_id=generation_id, stage=stage,
                    definition_fingerprint=vocabulary_fingerprint(),
                    product_fingerprint="" if stage == "staged" else f"p-{fam}",
                    observed_at=NOW, status="pass",
                )

        return Port()


def build(tmp_path, env, authority, *, with_authorizer=True):
    dataset = DatasetStore(str(tmp_path / "publication"))
    storage = dataset.authoritative_publisher(
        publisher_identity="publisher-uai", approved_publisher_identity="publisher-uai"
    )
    publisher = OntologyGenerationPublisher(
        storage, validator=OntologyValidator(),
        approved_publisher_identity="publisher-uai",
    )
    ports = Ports()
    check = MaintenanceConsumerCheck(
        ports={f: ports.make(f) for f in CONSUMER_FAMILIES},
        definition_fingerprint=vocabulary_fingerprint, clock=lambda: NOW,
    )
    materialized = []

    def materialize(candidate):
        materialized.append(candidate.generation_id)
        return {"status": "completed"}

    authorizer = (
        MaintenanceAuthorizer(
            reader=authority.reader(), store=env.store,
            trusted_records=FirstAdmissionLedger(env.tmp / "ledger.json").reader(),
        ) if with_authorizer else None
    )
    worker = PublisherWorker(
        dispatches=PublisherDispatchStore(str(env.dispatch_path)).publisher(),
        publisher=publisher, publisher_identity="publisher-uai",
        owner_id="worker-1",
        fence_allocator=MonotonicFenceAllocator(OneLakeDocumentStore(str(env.dispatch_path))),
        materialize=materialize, consumer_check=check, now=lambda: NOW,
        maintenance_authorizer=authorizer,
    )
    return storage, worker, materialized


def dispatched(tmp_path, monkeypatch, authority):
    patch_inventory(monkeypatch)
    env = Env(tmp_path, "pub")
    seed_reviewed_proposals(tmp_path, monkeypatch, env)
    env.run(env.processor(
        maintenance=maintenance_for(authority),
        ledger=FirstAdmissionLedger(tmp_path / "ledger.json"),
    ))
    env.tmp = tmp_path
    return env


def active(storage):
    pointer = storage.read_pointer()
    return getattr(getattr(pointer, 'pointer', None), 'active_generation', None)


def final(env):
    rows = PublisherDispatchStore(str(env.dispatch_path)).publisher()
    return rows


def test_maintenance_dispatch_reauthorizes_to_immutable_stage(tmp_path, monkeypatch, authority):
    env = dispatched(tmp_path, monkeypatch, authority)
    storage, worker, materialized = build(tmp_path, env, authority)

    class StageOnlyMaterializer:
        maintenance_candidate_bound = True
        journal = SimpleNamespace(read=lambda: None)

        def preflight(self, candidate):
            assert candidate.source_binding

        def bind(self, **kwargs):
            raise RuntimeError("offline_stage_only")

        def __call__(self, candidate):
            pytest.fail("the stage-only fixture must not materialize")

    # This fixture tests stage authorization only; it is not a real source verifier.
    worker._materialize = StageOnlyMaterializer()
    before = active(storage)
    result = worker.run_once(now=NOW, limit=1)
    # Stage is authorized and persisted, but the test double stops before writes.
    assert result["failed"] == 1 and result["succeeded"] == 0
    assert materialized == []
    assert active(storage) == before
    gen_id = env.published()[0]["candidate"]["generation_id"]
    staged = storage.read_generation(gen_id)
    assert [r for r in staged["relationships"] if r["source"] == "model"]
    # Receipts show independent stage authorization and no materialization.
    view = PublisherDispatchStore(str(env.dispatch_path)).publisher()
    row = view.list_due_publish(now=NOW + timedelta(days=2), limit=5)[0]
    steps = [r["step"] for r in row["receipts"]]
    assert "maintenance_stage_authorization" in steps
    assert "fabric_materialization" not in steps and "pointer_cas" not in steps
    assert row["status"] != "succeeded"


def test_maintenance_marker_without_binding_cannot_materialize(
    tmp_path, monkeypatch, authority
):
    env = dispatched(tmp_path, monkeypatch, authority)
    storage, worker, materialized = build(tmp_path, env, authority)
    worker._materialize.maintenance_candidate_bound = True
    before = env.published()

    result = worker.run_once(now=NOW, limit=1)

    assert result["blocked"] == 1
    assert result["failed"] == 0
    assert materialized == []
    assert storage.read_pointer().pointer is None
    assert env.published() == before
    gen_id = before[0]["candidate"]["generation_id"]
    assert not storage.generation_exists(gen_id)


def test_missing_authorizer_denies_model_rows_before_pointer(tmp_path, monkeypatch, authority):
    env = dispatched(tmp_path, monkeypatch, authority)
    storage, worker, materialized = build(tmp_path, env, authority, with_authorizer=False)
    before = active(storage)
    assert worker.run_once(now=NOW, limit=1)["succeeded"] == 0
    assert materialized == []
    assert active(storage) == before


def test_revocation_between_dispatch_and_publish_denies(tmp_path, monkeypatch, authority):
    env = dispatched(tmp_path, monkeypatch, authority)
    storage, worker, materialized = build(tmp_path, env, authority)
    authority.control["kill"] = True
    before = active(storage)
    assert worker.run_once(now=NOW, limit=1)["succeeded"] == 0
    assert materialized == []
    assert active(storage) == before


def test_authorizer_rejects_added_unreviewed_edge_and_forged_row(tmp_path, monkeypatch, authority):
    from ontology_discovery.publisher import OntologyGenerationCandidate

    env = dispatched(tmp_path, monkeypatch, authority)
    row = env.published()[0]
    raw = row["candidate"]
    authorizer = MaintenanceAuthorizer(
            reader=authority.reader(), store=env.store,
            trusted_records=FirstAdmissionLedger(env.tmp / "ledger.json").reader(),
        )

    def candidate(relationships):
        return OntologyGenerationCandidate(
            generation_id=raw["generation_id"],
            source_generation=row["source_generation_id"],
            entities=tuple(raw["entities"]),
            relationships=tuple(relationships),
            proposal_lineage=tuple(raw["proposal_lineage"]),
            decision_lineage=tuple(raw["decision_lineage"]),
            policy_version=raw["policy_version"],
            schema_version=raw["schema_version"],
        )

    good = authorizer.model_rows(raw["relationships"])
    assert len(good) == 1
    assert authorizer.authorize(candidate(raw["relationships"]))["model_rows"]
    # Forged identity, tampered scope and an added second (unreviewed) edge all deny.
    base = list(raw["relationships"])
    forged = {**good[0], "resource_id": "maintenance-rel://forged"}
    tampered = {**good[0], "scope": "tenant-2:sub-9:other"}
    for variant in (
        [r for r in base if r is not good[0]] + [forged],
        [r for r in base if r is not good[0]] + [tampered],
        [*base, forged],
        [r for r in base if r is not good[0]] + [{**good[0], "confidence": 0.1}],
    ):
        with pytest.raises(MaintenanceDenied):
            authorizer.authorize(candidate(variant))


@pytest.mark.parametrize("source", [" model ", "\tAI  ", " LlM\n"])
def test_noncanonical_model_source_cannot_bypass_authorization(
    tmp_path, monkeypatch, authority, source
):
    from ontology_discovery.publisher import OntologyGenerationCandidate

    env = dispatched(tmp_path, monkeypatch, authority)
    storage, worker, _ = build(tmp_path, env, authority)
    raw_dispatch = env.published()[0]
    raw = raw_dispatch["candidate"]
    row = next(r for r in raw["relationships"] if r.get("source") == "model")
    tampered = {**row, "source": source}
    tampered.pop("model_derived", None)
    candidate = OntologyGenerationCandidate(
        generation_id=raw["generation_id"],
        source_generation=raw_dispatch["source_generation_id"],
        entities=tuple(raw["entities"]),
        relationships=tuple(
            tampered if r is row else r for r in raw["relationships"]
        ),
        proposal_lineage=tuple(raw["proposal_lineage"]),
        decision_lineage=tuple(raw["decision_lineage"]),
        policy_version=raw["policy_version"],
        schema_version=raw["schema_version"],
    )
    authorizer = worker._maintenance
    report = worker._publisher._validate(
        candidate, {family: True for family in CONSUMER_FAMILIES}, authorizer
    )

    assert report.graph.passed
    assert report.model_derived_relationships == 1
    assert not report.passed
    assert authorizer.model_rows(candidate.relationships) == [tampered]
    with pytest.raises(MaintenanceDenied, match="model_edge_not_released"):
        authorizer.authorize(candidate)
    with pytest.raises(PublicationSafetyError, match="maintenance authorization denied at pre_stage"):
        worker._publisher.publish(
            candidate,
            publisher_identity="publisher-uai",
            checkpoint_ids=APPROVED_PUBLICATION_CHECKPOINTS,
            pointer_conditions=GenerationPointerConditions.initial(),
            owner_id="worker-1",
            fence=1,
            consumer_compatibility={family: True for family in CONSUMER_FAMILIES},
            cancellation_check=lambda: False,
            lease_guard=lambda: None,
            maintenance_authorizer=authorizer,
        )
    assert not storage.generation_exists(candidate.generation_id)
    assert storage.read_pointer().pointer is None


def test_worker_requires_maintenance_observer_consumer_check(tmp_path, monkeypatch, authority):
    env = dispatched(tmp_path, monkeypatch, authority)
    with pytest.raises(ValueError, match="independent_consumer_observers"):
        PublisherWorker(
            dispatches=PublisherDispatchStore(str(env.dispatch_path)).publisher(),
            publisher=object(), publisher_identity="p", owner_id="o",
            fence_allocator=object(), materialize=lambda c: {}, now=lambda: NOW,
            consumer_check=lambda s, g: {f: True for f in CONSUMER_FAMILIES},
            maintenance_authorizer=MaintenanceAuthorizer(
            reader=authority.reader(), store=env.store,
            trusted_records=FirstAdmissionLedger(env.tmp / "ledger.json").reader(),
        ),
        )
