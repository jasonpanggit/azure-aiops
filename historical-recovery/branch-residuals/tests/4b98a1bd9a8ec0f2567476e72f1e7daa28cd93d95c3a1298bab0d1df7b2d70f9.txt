"""Verify Gold entity provenance against real local publication artifacts."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from fabric.medallion_health import FreshnessSloConfig
from ontology_discovery.gold_source_provenance import verify_gold_entity_source
from ontology_discovery.maintenance_materialization import (
    _hash,
    read_verified_staged_generation,
)
from ontology_discovery.publisher import PublicationSafetyError
from ontology_discovery.source_binding import verify_fresh_bound_source
from tests.test_ontology_inventory_coverage import CONNECTION
from tests.test_ontology_source_binding import _local_worker, _produce


def _arguments(
    *,
    reader,
    publication,
    source_root: str | Path,
    clock,
) -> dict:
    return {
        "reader": reader,
        "storage": publication,
        "source_root": source_root,
        "connection_id": CONNECTION.connection_id,
        "expected_target": "test-target",
        "freshness": FreshnessSloConfig(),
        "clock": clock,
        "max_rows": 100_000,
        "max_bytes": 64 * 1024 * 1024,
        "max_delta_decoded_bytes": 64 * 1024 * 1024,
        "max_delta_files": 2_048,
        "max_staged_artifact_bytes": 64 * 1024 * 1024,
        "max_ingestion_generation_bytes": 64 * 1024 * 1024,
        "max_control_document_bytes": 64 * 1024 * 1024,
        "max_receipt_entries": 2_048,
    }


def test_real_source_stage_and_pinned_entities_are_bound(tmp_path, monkeypatch):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    worker, materializer, _fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(now=clock[0])["succeeded"] == 1
    arguments = _arguments(
        reader=materializer.reader,
        publication=publication,
        source_root=ingestion.config.output_dir,
        clock=lambda: clock[0],
    )

    proof = verify_gold_entity_source(**arguments)

    assert proof.snapshot.generation_id == publication.read_pointer().pointer.active_generation
    assert proof.snapshot.table == "ontology_entities"
    assert proof.snapshot.rows()
    assert proof.source_generation == dispatch["source_generation_id"]
    assert proof.ingestion_generation == dispatch["candidate"]["source_binding"]["ingestion_generation"]
    assert proof.tenant_id == dispatch["candidate"]["source_binding"]["tenant_id"]
    assert proof.subscription_id == dispatch["candidate"]["source_binding"]["subscription_id"]
    assert proof.source_observed_at <= clock[0]
    changed = proof.snapshot.rows()
    changed[0]["resource_id"] = "changed"
    assert proof.snapshot.rows()[0]["resource_id"] != "changed"

    with pytest.raises(PublicationSafetyError, match="gold_source_target_conflict"):
        verify_gold_entity_source(**{**arguments, "expected_target": "different"})
    with pytest.raises(PublicationSafetyError, match="ingestion_source_root_conflict"):
        verify_gold_entity_source(**{**arguments, "source_root": tmp_path / "wrong-root"})
    with pytest.raises(PublicationSafetyError, match="ingestion_source_stale_or_future"):
        verify_gold_entity_source(
            **{**arguments, "clock": lambda: clock[0] + timedelta(hours=4)}
        )
    with pytest.raises(PublicationSafetyError, match="ingestion_source_stale_or_future"):
        verify_gold_entity_source(
            **{**arguments, "clock": lambda: clock[0] - timedelta(seconds=1)}
        )

    moments = iter([clock[0], clock[0] + timedelta(hours=4)])
    with pytest.raises(PublicationSafetyError, match="ingestion_source_stale_or_future"):
        verify_gold_entity_source(**{**arguments, "clock": lambda: next(moments)})
    moments = iter([clock[0], clock[0] - timedelta(seconds=1)])
    with pytest.raises(PublicationSafetyError, match="gold_source_clock_regressed"):
        verify_gold_entity_source(**{**arguments, "clock": lambda: next(moments)})

    with monkeypatch.context() as patch:
        original_read_pointer = publication.read_pointer
        pointer_reads = 0

        def changed_pointer(*, max_bytes):
            nonlocal pointer_reads
            pointer_reads += 1
            current = original_read_pointer(max_bytes=max_bytes)
            return current if pointer_reads == 1 else replace(current, etag="changed")

        patch.setattr(publication, "read_pointer", changed_pointer)
        with pytest.raises(PublicationSafetyError, match="gold_source_changed"):
            verify_gold_entity_source(**arguments)

    with monkeypatch.context() as patch:
        generation, receipt = materializer.reader.active()
        staged = publication.read_generation(generation)
        staged["entities"][0]["name"] = "different but internally rehashed"
        manifest = staged["manifest"]
        manifest["entity_hash"] = _hash(staged["entities"])
        manifest["content_hash"] = _hash(
            {key: value for key, value in manifest.items() if key not in {"content_hash", "complete"}}
        )
        altered_receipt = deepcopy(receipt)
        altered_receipt["entity_hash"] = manifest["entity_hash"]
        altered_receipt["content_hash"] = manifest["content_hash"]
        body = {key: value for key, value in altered_receipt.items() if key != "receipt_digest"}
        altered_receipt["receipt_digest"] = _hash(body)
        patch.setattr(
            materializer.reader,
            "active",
            lambda **_controls: (generation, altered_receipt),
        )
        patch.setattr(
            publication,
            "read_generation",
            lambda _generation, *, max_artifact_bytes: deepcopy(staged),
        )
        with pytest.raises(PublicationSafetyError, match="gold_source_generation_conflict"):
            verify_gold_entity_source(**arguments)

    source_file = (
        Path(ingestion.config.output_dir)
        / "generations"
        / proof.ingestion_generation
        / "situations"
        / "source_status.jsonl"
    )
    original_source = source_file.read_bytes()
    try:
        source_file.write_bytes(original_source + b'{}\n')
        with pytest.raises(PublicationSafetyError, match="gold_source_unverified"):
            verify_gold_entity_source(**arguments)
    finally:
        source_file.write_bytes(original_source)

    read_generation = publication.read_generation

    def tampered_generation(generation_id, *, max_artifact_bytes):
        staged = read_generation(
            generation_id, max_artifact_bytes=max_artifact_bytes
        )
        staged["entities"][0]["name"] = "tampered"
        return staged

    monkeypatch.setattr(publication, "read_generation", tampered_generation)
    with pytest.raises(PublicationSafetyError, match="staged_generation_tampered"):
        verify_gold_entity_source(**arguments)


def test_real_source_enforces_aggregate_decoded_delta_bytes(tmp_path, monkeypatch):
    clock, ingestion, dispatches, _dispatch = _produce(tmp_path, monkeypatch)
    worker, materializer, _fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(now=clock[0])["succeeded"] == 1
    arguments = _arguments(
        reader=materializer.reader,
        publication=publication,
        source_root=ingestion.config.output_dir,
        clock=lambda: clock[0],
    )
    delta = materializer.reader._delta
    original_scan = delta.read_batches
    decoded_sizes = []

    def observe_scan(uri, *, version, columns, batch_size, max_files):
        for batch in original_scan(
            uri, version=version, columns=columns, batch_size=batch_size, max_files=max_files
        ):
            decoded_sizes.append(batch.nbytes)
            yield batch

    monkeypatch.setattr(delta, "read_batches", observe_scan)
    monkeypatch.setattr(delta, "read", lambda *_args, **_kwargs: pytest.fail("unbounded read"))
    assert verify_gold_entity_source(**arguments).snapshot.rows()
    limit = sum(decoded_sizes)
    assert limit > 0
    assert verify_gold_entity_source(
        **{**arguments, "max_delta_decoded_bytes": limit}
    ).snapshot.rows()
    with pytest.raises(PublicationSafetyError, match="product_snapshot_decoded_limit"):
        verify_gold_entity_source(
            **{**arguments, "max_delta_decoded_bytes": limit - 1}
        )


@pytest.mark.parametrize(
    "field", ["max_rows", "max_bytes", "max_delta_decoded_bytes", "max_delta_files"]
)
@pytest.mark.parametrize("limit", [0, -1, True, 1.5, 10**100])
def test_invalid_delta_scan_limit_fails_before_reads(tmp_path, field, limit):
    arguments = _arguments(
        reader=SimpleNamespace(),
        publication=SimpleNamespace(),
        source_root=tmp_path,
        clock=lambda: pytest.fail("unexpected clock read"),
    )
    arguments[field] = limit

    with pytest.raises(PublicationSafetyError, match="gold_source_configuration_invalid"):
        verify_gold_entity_source(**arguments)


def test_gold_provenance_rejects_legacy_snapshot_reader(tmp_path):
    class _LegacyReader:
        def read_verified_snapshot(
            self, table, *, max_rows, max_bytes,
            max_control_document_bytes, max_receipt_entries,
        ):
            pytest.fail("legacy snapshot reader was called")

    publication = SimpleNamespace(
        read_pointer=lambda *, max_bytes: SimpleNamespace(pointer=object(), etag="etag")
    )
    arguments = _arguments(
        reader=_LegacyReader(),
        publication=publication,
        source_root=tmp_path,
        clock=lambda: datetime.now(UTC),
    )

    with pytest.raises(PublicationSafetyError, match="gold_control_unavailable"):
        verify_gold_entity_source(**arguments)


def test_gold_provenance_rejects_variadic_snapshot_reader(tmp_path):
    class _VariadicReader:
        def read_verified_snapshot(self, *_args, **_kwargs):
            pytest.fail("unqualified snapshot reader was called")

    publication = SimpleNamespace(
        read_pointer=lambda *, max_bytes: SimpleNamespace(pointer=object(), etag="etag")
    )
    arguments = _arguments(
        reader=_VariadicReader(),
        publication=publication,
        source_root=tmp_path,
        clock=lambda: datetime.now(UTC),
    )

    with pytest.raises(PublicationSafetyError, match="gold_control_unavailable"):
        verify_gold_entity_source(**arguments)


def test_gold_provenance_preserves_internal_snapshot_type_error(tmp_path):
    class _BrokenReader:
        def read_verified_snapshot(
            self, table, *, max_rows, max_bytes, max_delta_decoded_bytes,
            max_delta_files, max_control_document_bytes, max_receipt_entries,
        ):
            raise TypeError("snapshot implementation failed")

    publication = SimpleNamespace(
        read_pointer=lambda *, max_bytes: SimpleNamespace(pointer=object(), etag="etag")
    )
    arguments = _arguments(
        reader=_BrokenReader(),
        publication=publication,
        source_root=tmp_path,
        clock=lambda: datetime.now(UTC),
    )

    with pytest.raises(TypeError, match="snapshot implementation failed"):
        verify_gold_entity_source(**arguments)


def test_staged_artifact_limit_is_enforced_at_the_exact_input_boundary(
    tmp_path, monkeypatch
):
    clock, ingestion, dispatches, _dispatch = _produce(tmp_path, monkeypatch)
    worker, materializer, _fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(now=clock[0])["succeeded"] == 1
    arguments = _arguments(
        reader=materializer.reader,
        publication=publication,
        source_root=ingestion.config.output_dir,
        clock=lambda: clock[0],
    )
    generation = publication.read_pointer().pointer.active_generation
    directory = tmp_path / "publication" / "generations" / generation
    names = (
        "entities",
        "relationships",
        "manifest",
        "lineage",
        "validation",
        "compatibility",
        "audit-result",
        "audit-intent",
    )
    limit = max(
        (directory / f"{name}.json").stat().st_size
        for name in names
        if (directory / f"{name}.json").is_file()
    )

    assert verify_gold_entity_source(
        **{**arguments, "max_staged_artifact_bytes": limit}
    ).snapshot.rows()
    with pytest.raises(PublicationSafetyError, match="staged_generation_artifact_limit"):
        verify_gold_entity_source(
            **{**arguments, "max_staged_artifact_bytes": limit - 1}
        )


@pytest.mark.parametrize("limit", [0, -1, True, 1.5, 10**100])
def test_invalid_staged_artifact_limit_fails_before_reads(tmp_path, limit):
    arguments = _arguments(
        reader=SimpleNamespace(),
        publication=SimpleNamespace(),
        source_root=tmp_path,
        clock=lambda: pytest.fail("unexpected clock read"),
    )
    arguments["max_staged_artifact_bytes"] = limit

    with pytest.raises(PublicationSafetyError, match="gold_source_configuration_invalid"):
        verify_gold_entity_source(**arguments)


def test_staged_verification_never_falls_back_to_an_unbounded_reader():
    class _LegacyStorage:
        def read_generation(self, generation_id):
            pytest.fail(f"unexpected unbounded read of {generation_id}")

    with pytest.raises(PublicationSafetyError, match="staged_generation_unavailable"):
        read_verified_staged_generation(
            _LegacyStorage(), "generation", max_artifact_bytes=1024
        )


def test_source_freshness_enforces_per_dataset_boundary_and_future_time(
    tmp_path, monkeypatch
):
    clock, ingestion, _dispatches, dispatch = _produce(tmp_path, monkeypatch)
    binding = dispatch["candidate"]["source_binding"]
    arguments = {
        "value": binding,
        "connection_id": CONNECTION.connection_id,
        "logical_source_generation": dispatch["source_generation_id"],
        "source_root": ingestion.config.output_dir,
        "max_age_seconds": 3 * 60 * 60,
    }
    at_boundary = verify_fresh_bound_source(
        **arguments, now=clock[0] + timedelta(hours=3)
    )
    assert at_boundary.binding() == binding
    assert at_boundary.oldest_observed_at <= clock[0]
    with pytest.raises(ValueError, match="ingestion_source_stale_or_future"):
        verify_fresh_bound_source(
            **arguments, now=clock[0] + timedelta(hours=3, seconds=1)
        )
    with pytest.raises(ValueError, match="ingestion_source_stale_or_future"):
        verify_fresh_bound_source(**arguments, now=clock[0] - timedelta(seconds=1))


@pytest.mark.parametrize("seconds", [0, -1, True, float("nan"), float("inf"), 10**1000])
def test_invalid_freshness_limit_fails_before_read(tmp_path, seconds):
    with pytest.raises(ValueError, match="ingestion_source_freshness_limit_invalid"):
        verify_fresh_bound_source(
            {},
            connection_id="connection",
            logical_source_generation="source",
            source_root=tmp_path / "unavailable",
            now=datetime.now(UTC),
            max_age_seconds=seconds,
        )


@pytest.mark.parametrize(
    "freshness",
    [
        FreshnessSloConfig(default_cadence_minutes=float("nan")),
        FreshnessSloConfig(default_cadence_minutes=-1, default_slo_multiplier=-1),
        FreshnessSloConfig(default_slo_multiplier=True),
        FreshnessSloConfig(tables={"ontology_entities": {"cadence_minutes": 0}}),
    ],
)
def test_invalid_slo_fails_before_product_or_source_reads(tmp_path, freshness):
    reader = SimpleNamespace(
        read_verified_snapshot=lambda *_args, **_kwargs: pytest.fail("unexpected read")
    )
    arguments = _arguments(
        reader=reader,
        publication=SimpleNamespace(),
        source_root=tmp_path,
        clock=lambda: None,
    )
    arguments["freshness"] = freshness

    with pytest.raises(PublicationSafetyError, match="gold_source_freshness_invalid"):
        verify_gold_entity_source(**arguments)
