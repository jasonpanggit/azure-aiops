"""A source-bound dispatch must not bypass source verification."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from test_ontology_publisher_runtime import _candidate, _worker

from ontology_discovery.dispatch_store import PublisherDispatchStore
from ontology_discovery.publisher import PublicationSafetyError
from ontology_discovery.publisher_worker import _candidate_from_dispatch
from ontology_discovery.source_binding import build_source_binding, source_root_digest
from storage.datasets import GenerationPointerConditions

NOW = datetime(2026, 9, 7, 7, 0, tzinfo=UTC)


class _CandidateMaterializerWithoutSourcePreflight:
    maintenance_candidate_bound = True

    def bind(self, **_kwargs):
        pass

    def __call__(self, _candidate):
        pytest.fail("The unqualified materializer must not run")


class _CandidateMaterializerWithRejectedSource(_CandidateMaterializerWithoutSourcePreflight):
    def preflight(self, _candidate):
        raise ValueError("ingestion_source_root_conflict")


def _bound_payload(tmp_path, *, model_rows):
    payload = _candidate()
    payload["source_binding"] = build_source_binding(
        connection_id="connection-a",
        tenant_id="tenant-a",
        subscription_id="subscription-a",
        logical_source_generation="source-17",
        ingestion_generation="ingestion-17",
        manifest_hash="a" * 64,
        root_hash=source_root_digest(tmp_path / "source"),
        observed_at=NOW.isoformat(),
    )
    if model_rows:
        payload["relationships"][0]["source"] = "model"
        payload["relationships"][0]["model_derived"] = True
    return payload


@pytest.mark.parametrize("model_rows", [False, True])
def test_unqualified_source_bound_dispatch_stays_unclaimed(tmp_path, model_rows):
    events = []
    dispatch_root, storage, worker = _worker(tmp_path, events)
    worker._materialize = _CandidateMaterializerWithoutSourcePreflight()
    if model_rows:
        worker._maintenance = object()
    coordinator = PublisherDispatchStore(dispatch_root).coordinator()
    dispatch, _ = coordinator.create_publish(
        run_id="run-17",
        connection_id="connection-a",
        source_generation_id="source-17",
        candidate=_bound_payload(tmp_path, model_rows=model_rows),
        now=NOW,
        staged=True,
    )
    pending = coordinator.activate_publish(
        dispatch["dispatch_id"], content_hash=dispatch["content_hash"], now=NOW
    )

    result = worker.run_once(now=NOW, limit=1)

    assert result == {
        "selected": 1, "succeeded": 0, "failed": 0, "contended": 0, "blocked": 1
    }
    assert coordinator.get_publish(dispatch["dispatch_id"]) == pending
    assert storage.read_pointer().pointer is None
    assert events == []


@pytest.mark.parametrize("model_rows", [False, True])
def test_rejected_bound_source_stays_unclaimed(tmp_path, model_rows, caplog):
    events = []
    dispatch_root, storage, worker = _worker(tmp_path, events)
    worker._materialize = _CandidateMaterializerWithRejectedSource()
    if model_rows:
        worker._maintenance = object()
    coordinator = PublisherDispatchStore(dispatch_root).coordinator()
    dispatch, _ = coordinator.create_publish(
        run_id="run-17",
        connection_id="connection-a",
        source_generation_id="source-17",
        candidate=_bound_payload(tmp_path, model_rows=model_rows),
        now=NOW,
        staged=True,
    )
    pending = coordinator.activate_publish(
        dispatch["dispatch_id"], content_hash=dispatch["content_hash"], now=NOW
    )

    result = worker.run_once(now=NOW, limit=1)

    assert result["blocked"] == 1
    assert "reason_code=ingestion_source_root_conflict" in caplog.text
    assert coordinator.get_publish(dispatch["dispatch_id"]) == pending
    assert storage.read_pointer().pointer is None
    assert events == []


@pytest.mark.parametrize("model_rows", [False, True])
def test_source_bound_publication_requires_preflight_before_staging(tmp_path, model_rows):
    events = []
    dispatch_root, storage, worker = _worker(tmp_path, events)
    coordinator = PublisherDispatchStore(dispatch_root).coordinator()
    dispatch, _ = coordinator.create_publish(
        run_id="run-17",
        connection_id="connection-a",
        source_generation_id="source-17",
        candidate=_bound_payload(tmp_path, model_rows=model_rows),
        now=NOW,
    )
    candidate = _candidate_from_dispatch(dispatch, allow_model_rows=model_rows)
    authorizer = (
        SimpleNamespace(authorize=lambda _candidate: pytest.fail("Must fail before admission"))
        if model_rows
        else None
    )

    with pytest.raises(
        PublicationSafetyError, match="source_bound_candidate_materializer_required"
    ):
        worker._publisher.publish(
            candidate,
            publisher_identity="publisher-uai",
            checkpoint_ids={"approve-pointer-cutover", "approve-publisher-rbac"},
            pointer_conditions=GenerationPointerConditions.from_snapshot(storage.read_pointer()),
            owner_id="worker",
            fence=1,
            consumer_compatibility={"api": True},
            cancellation_check=lambda: False,
            lease_guard=lambda: None,
            materialize_generation=_CandidateMaterializerWithoutSourcePreflight(),
            maintenance_authorizer=authorizer,
        )

    assert storage.read_pointer().pointer is None
    assert events == []
