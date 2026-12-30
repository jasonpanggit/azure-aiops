from __future__ import annotations

from dataclasses import replace

import pytest

from fabric.dataset_mapper import temporal_products_from_legacy
from fabric_pipelines.exposure_history_slim import (
    load_slim_exposure_history,
    materialize_temporal_exposure_tables_slim,
)
from fabric_pipelines.vulnerability_pipeline import (
    ExposureGoldFabricPublisher,
    materialize_temporal_exposure_tables,
)
from intelligence.vulnerability.exposure_projection import (
    build_temporal_projection,
    project_exposure_gold,
    reconcile_exposure_gold,
)
from intelligence.vulnerability.exposure_provenance import ExposureProvenanceIndex
from storage.delta_writer import DeltaWriter
from storage.onelake_documents import OneLakeDocumentStore

TENANT = "tenant-a"
SUBSCRIPTION = "sub-a"
TARGET = (
    "/subscriptions/sub-a/resourceGroups/rg/providers/"
    "Microsoft.Compute/virtualMachines/vm-a"
)
PROJECTED_AT = "2026-09-14T00:05:00Z"


def _finding(
    kb: str,
    connection_id: str,
    *,
    generation: str,
    observed_at: str = "2026-09-14T00:00:00Z",
) -> dict:
    return {
        "tenant_id": TENANT,
        "subscription_id": SUBSCRIPTION,
        "resource_id": f"finding://{connection_id}/{kb}",
        "ingestion_run_id": generation,
        "connection_id": connection_id,
        "target_resource_id": TARGET,
        "kb_id": kb,
        "update_name": f"Update {kb}",
        "severity": "Critical",
        "status": "missing",
        "last_modified": observed_at,
    }


def _snapshot(
    connection_id: str,
    *,
    generation: str,
    completeness: str = "complete",
    status: str = "succeeded",
    freshness: str = "fresh",
    findings: list[dict] | None = None,
    replaces_legacy_connection_id: str = "",
) -> dict[str, list[dict]]:
    snapshot_findings = list(findings or [])
    return {
        "silver_patch_findings": snapshot_findings,
        "silver_patch_snapshot_findings": snapshot_findings,
        "metadata_patch_snapshot": [
            {
                "tenant_id": TENANT,
                "subscription_id": SUBSCRIPTION,
                "resource_id": (
                    f"patch-snapshot://{TENANT}/{SUBSCRIPTION}/{connection_id}"
                ),
                "timestamp": PROJECTED_AT,
                "change_version": generation,
                "ingestion_run_id": generation,
                "connection_id": connection_id,
                "source_generation": generation,
                "replaces_legacy_connection_id": replaces_legacy_connection_id,
                "status": status,
                "completeness": completeness,
                "freshness": freshness,
                "freshness_at": PROJECTED_AT,
                "freshness_threshold_seconds": 3600,
                "represented_count": len(snapshot_findings),
                "expected_count": len(snapshot_findings),
            }
        ],
    }


def _merge_snapshots(*snapshots: dict[str, list[dict]]) -> dict[str, list[dict]]:
    return {
        table_name: [
            row
            for snapshot in snapshots
            for row in snapshot.get(table_name, ())
        ]
        for table_name in {
            table_name
            for snapshot in snapshots
            for table_name in snapshot
        }
    }


def _historical_five(*, generation: str = "generation-old"):
    datasets = {
        "silver_patch_findings": [
            _finding(f"KB{index}", f"legacy:{SUBSCRIPTION}", generation=generation)
            for index in range(1, 6)
        ]
    }
    return materialize_temporal_exposure_tables(
        temporal_products_from_legacy(
            datasets,
            generation_id=generation,
            ingested_at="2026-09-13T00:05:00Z",
        )
    )


def _materialize_refresh(
    *,
    completeness: str,
    status: str = "succeeded",
    freshness: str = "fresh",
    healthy_empty: bool = False,
    existing_rows: list[dict] | tuple[dict, ...] | None = None,
):
    generation = "generation-current"
    findings = (
        []
        if healthy_empty
        else [_finding("KB1", "demo", generation=generation)]
    )
    datasets = _snapshot(
        "demo",
        generation=generation,
        completeness=completeness,
        status=status,
        freshness=freshness,
        findings=findings,
    )
    projection = temporal_products_from_legacy(
        datasets,
        generation_id=generation,
        ingested_at=PROJECTED_AT,
    )
    historical = _historical_five()
    materialized = materialize_temporal_exposure_tables(
        projection,
        existing_rows=(
            historical.all_observation_rows
            if existing_rows is None
            else existing_rows
        ),
    )
    return datasets, materialized


def _gold_datasets(
    datasets: dict[str, list[dict]],
    materialized,
) -> dict[str, list[dict]]:
    return {
        **datasets,
        "gold_exposure_current": list(materialized.current_rows),
        "silver_exposure_observations": list(materialized.all_observation_rows),
        "gold_container_exposure_current": [],
        "silver_container_vulnerability_observations": [],
        "metadata_source_status": [],
        "silver_exposure_enrichment": [],
        "silver_defender_secure_scores": [],
    }


def test_a_later_successful_install_is_not_counted_as_pending() -> None:
    generation = "generation-current"
    attempts = [
        ("KB1", "missing", "2026-09-13T01:00:00Z"),
        ("KB2", "installation_failed", "2026-09-13T01:00:00Z"),
        ("KB2", "installation_failed", "2026-09-13T02:00:00Z"),
        ("KB2", "installed", "2026-09-13T03:00:00Z"),
        ("KB3", "installed", "2026-09-13T01:00:00Z"),
        ("KB3", "installation_failed", "2026-09-13T02:00:00Z"),
        ("KB4", "missing", "2026-09-13T01:00:00Z"),
        ("KB4", "installed", "2026-09-13T02:00:00Z"),
    ]
    findings = [
        {
            **_finding(kb, "demo", generation=generation, observed_at=at),
            "resource_id": f"finding://demo/{kb}/{index}",
            "status": status,
        }
        for index, (kb, status, at) in enumerate(attempts)
    ]
    datasets = _snapshot("demo", generation=generation, findings=findings)
    materialized = materialize_temporal_exposure_tables(
        temporal_products_from_legacy(datasets, generation_id=generation, ingested_at=PROJECTED_AT)
    )
    gold_datasets = _gold_datasets(datasets, materialized)

    projection = project_exposure_gold(gold_datasets, generation_id="gold-current", projected_at=PROJECTED_AT)

    reconcile_exposure_gold(gold_datasets, projection)  # raises when the check and the view disagree
    assert {fact["weakness_id"] for fact in projection.facts if fact["active"]} == {"KB1", "KB3"}
    # Updates that are no longer pending leave the current view instead of lingering as closed rows.
    assert {row["weakness_id"] for row in materialized.current_rows} == {"KB1", "KB3"}


def test_complete_snapshot_reconciles_five_to_one_and_keeps_history() -> None:
    historical = _historical_five()
    historical_by_id = {
        row["observation_id"]: row for row in historical.all_observation_rows
    }
    datasets, materialized = _materialize_refresh(completeness="complete")

    assert len(materialized.current_rows) == 1
    assert materialized.current_rows[0]["weakness_id"] == "KB1"
    assert len(materialized.all_observation_rows) == 6
    refreshed_by_id = {
        row["observation_id"]: row for row in materialized.all_observation_rows
    }
    assert all(
        refreshed_by_id[observation_id] == row
        for observation_id, row in historical_by_id.items()
    )

    projection = project_exposure_gold(
        _gold_datasets(datasets, materialized),
        generation_id="gold-current",
        projected_at=PROJECTED_AT,
    )
    assert len(projection.facts) == 1
    assert projection.facts[0]["connection_id"] == "demo"
    assert projection.facts[0]["source_generation_id"] == "generation-current"


@pytest.mark.parametrize(
    ("completeness", "status", "freshness"),
    [
        ("partial", "partial", "fresh"),
        ("stale", "partial", "stale"),
        ("unavailable", "partial", "fresh"),
        ("complete", "failed-with-lkg", "fresh"),
    ],
)
def test_non_authoritative_snapshot_preserves_five_current_keys(
    completeness: str,
    status: str,
    freshness: str,
) -> None:
    _datasets, materialized = _materialize_refresh(
        completeness=completeness,
        status=status,
        freshness=freshness,
    )

    assert len(materialized.current_rows) == 5
    assert all(row["active"] for row in materialized.current_rows)


def test_healthy_empty_snapshot_removes_all_aum_current_keys() -> None:
    _datasets, materialized = _materialize_refresh(
        completeness="healthy-empty",
        healthy_empty=True,
    )

    assert materialized.current_rows == ()
    assert len(materialized.all_observation_rows) == 5


def test_complete_snapshot_closes_aum_but_preserves_mixed_defender_evidence() -> None:
    historical = _historical_five()
    defender = build_temporal_projection(
        [
            {
                "tenant_id": TENANT,
                "connection_id": "defender",
                "source_family": "defender_subassessment",
                "target_id": TARGET,
                "target_kind": "server",
                "weakness_id": "KB2",
                "weakness_kind": "kb",
                "status": "unhealthy",
                "provider_operation_id": "defender-kb2",
                "provider_event_time": "2026-09-13T01:00:00Z",
                "provider_event_time_quality": "provider",
            }
        ],
        generation_id="generation-defender",
        ingested_at="2026-09-13T01:05:00Z",
    )
    mixed = materialize_temporal_exposure_tables(
        defender,
        existing_rows=historical.all_observation_rows,
    )
    generation = "generation-current"
    datasets = _snapshot(
        "demo",
        generation=generation,
        findings=[_finding("KB1", "demo", generation=generation)],
    )
    refreshed = materialize_temporal_exposure_tables(
        temporal_products_from_legacy(
            datasets,
            generation_id=generation,
            ingested_at=PROJECTED_AT,
        ),
        existing_rows=mixed.all_observation_rows,
    )

    assert {row["weakness_id"] for row in refreshed.current_rows} == {
        "KB1",
        "KB2",
    }
    kb2 = next(row for row in refreshed.current_rows if row["weakness_id"] == "KB2")
    assert kb2["active_source_families"] == ["defender"]


def test_tied_legacy_and_demo_provenance_uses_authoritative_connection() -> None:
    generation = "generation-current"
    legacy = _finding("KB1", f"legacy:{SUBSCRIPTION}", generation=generation)
    demo = _finding("KB1", "demo", generation=generation)
    historical = materialize_temporal_exposure_tables(
        temporal_products_from_legacy(
            {"silver_patch_findings": [legacy]},
            generation_id=generation,
            ingested_at=PROJECTED_AT,
        )
    )
    datasets = _snapshot("demo", generation=generation, findings=[demo])
    materialized = materialize_temporal_exposure_tables(
        temporal_products_from_legacy(
            datasets,
            generation_id=generation,
            ingested_at=PROJECTED_AT,
        ),
        existing_rows=historical.all_observation_rows,
    )

    projection = project_exposure_gold(
        _gold_datasets(datasets, materialized),
        generation_id="gold-current",
        projected_at=PROJECTED_AT,
    )

    assert projection.facts[0]["connection_id"] == "demo"


def test_reconciliation_rejects_active_legacy_against_complete_demo_snapshot() -> None:
    datasets, materialized = _materialize_refresh(completeness="complete")
    gold_datasets = _gold_datasets(datasets, materialized)
    projection = project_exposure_gold(
        gold_datasets,
        generation_id="gold-current",
        projected_at=PROJECTED_AT,
    )
    fact = dict(projection.facts[0])
    fact["connection_id"] = f"legacy:{SUBSCRIPTION}"
    fact["scope_key"] = fact["scope_key"].replace("demo", f"legacy:{SUBSCRIPTION}")
    corrupted = replace(projection, facts=(fact,))

    with pytest.raises(ValueError, match="authoritative_patch_snapshot"):
        reconcile_exposure_gold(gold_datasets, corrupted)


@pytest.mark.parametrize(
    ("completeness", "status", "freshness"),
    [
        ("partial", "partial", "fresh"),
        ("stale", "partial", "stale"),
        ("complete", "failed-with-lkg", "fresh"),
    ],
)
def test_authoritative_empty_with_non_authoritative_sibling_preserves_legacy(
    completeness: str,
    status: str,
    freshness: str,
) -> None:
    generation = "generation-current"
    datasets = _merge_snapshots(
        _snapshot(
            "connection-a",
            generation=generation,
            completeness="healthy-empty",
        ),
        _snapshot(
            "connection-b",
            generation=generation,
            completeness=completeness,
            status=status,
            freshness=freshness,
        ),
    )
    materialized = materialize_temporal_exposure_tables(
        temporal_products_from_legacy(
            datasets,
            generation_id=generation,
            ingested_at=PROJECTED_AT,
        ),
        existing_rows=_historical_five().all_observation_rows,
    )

    assert len(materialized.current_rows) == 5
    assert {
        row["active_source_families"][0] for row in materialized.current_rows
    } == {"aum"}
    projection = project_exposure_gold(
        _gold_datasets(datasets, materialized),
        generation_id="gold-current",
        projected_at=PROJECTED_AT,
    )
    assert {
        row["connection_id"] for row in projection.facts if row["active"]
    } == {f"legacy:{SUBSCRIPTION}"}
    reconcile_exposure_gold(_gold_datasets(datasets, materialized), projection)


def test_all_known_authoritative_siblings_retire_legacy() -> None:
    generation = "generation-current"
    datasets = _merge_snapshots(
        _snapshot(
            "connection-a",
            generation=generation,
            completeness="healthy-empty",
        ),
        _snapshot(
            "connection-b",
            generation=generation,
            completeness="healthy-empty",
        ),
    )
    materialized = materialize_temporal_exposure_tables(
        temporal_products_from_legacy(
            datasets,
            generation_id=generation,
            ingested_at=PROJECTED_AT,
        ),
        existing_rows=_historical_five().all_observation_rows,
    )

    assert materialized.current_rows == ()
    projection = project_exposure_gold(
        _gold_datasets(datasets, materialized),
        generation_id="gold-current",
        projected_at=PROJECTED_AT,
    )
    assert projection.facts == ()
    reconcile_exposure_gold(_gold_datasets(datasets, materialized), projection)


def test_explicit_replacement_retires_only_mapped_legacy_scope() -> None:
    generation = "generation-current"
    historical = materialize_temporal_exposure_tables(
        temporal_products_from_legacy(
            {
                "silver_patch_findings": [
                    *[
                        _finding(
                            f"KB{index}",
                            f"legacy:{SUBSCRIPTION}",
                            generation="generation-old",
                        )
                        for index in range(1, 6)
                    ],
                    _finding(
                        "KB6",
                        "legacy:unmapped",
                        generation="generation-old",
                    ),
                ]
            },
            generation_id="generation-old",
            ingested_at="2026-09-13T00:05:00Z",
        )
    )
    datasets = _merge_snapshots(
        _snapshot(
            "connection-a",
            generation=generation,
            completeness="healthy-empty",
            replaces_legacy_connection_id=f"legacy:{SUBSCRIPTION}",
        ),
        _snapshot(
            "connection-b",
            generation=generation,
            completeness="partial",
            status="partial",
        ),
    )
    materialized = materialize_temporal_exposure_tables(
        temporal_products_from_legacy(
            datasets,
            generation_id=generation,
            ingested_at=PROJECTED_AT,
        ),
        existing_rows=historical.all_observation_rows,
    )

    assert len(materialized.current_rows) == 1
    assert materialized.current_rows[0]["weakness_id"] == "KB6"
    projection = project_exposure_gold(
        _gold_datasets(datasets, materialized),
        generation_id="gold-current",
        projected_at=PROJECTED_AT,
    )
    assert {row["connection_id"] for row in projection.facts} == {
        "legacy:unmapped"
    }
    reconcile_exposure_gold(_gold_datasets(datasets, materialized), projection)
    mapped = dict(projection.facts[0])
    mapped["connection_id"] = f"legacy:{SUBSCRIPTION}"
    mapped["scope_key"] = mapped["scope_key"].replace(
        "legacy:unmapped",
        f"legacy:{SUBSCRIPTION}",
    )
    with pytest.raises(ValueError, match="authoritative_patch_snapshot"):
        reconcile_exposure_gold(
            _gold_datasets(datasets, materialized),
            replace(projection, facts=(mapped,)),
        )


def test_two_generation_publication_retains_legacy_and_activates_demo(
    tmp_path,
) -> None:
    historical = _historical_five()
    old_datasets = _gold_datasets({}, historical)
    datasets, refreshed = _materialize_refresh(completeness="complete")
    new_datasets = _gold_datasets(datasets, refreshed)
    publisher = ExposureGoldFabricPublisher(
        table_root=tmp_path / "Tables",
        delta_writer=DeltaWriter(),
        pointer_store=OneLakeDocumentStore(tmp_path / "Files"),
    )

    publisher.publish(
        old_datasets,
        generation_id="gold-old",
        projected_at="2026-09-13T00:05:00Z",
    )
    result = publisher.publish(
        new_datasets,
        generation_id="gold-new",
        projected_at=PROJECTED_AT,
    )
    rows = DeltaWriter().read(tmp_path / "Tables/gold_exposure_facts")
    old = [row for row in rows if row["read_model_generation_id"] == "gold-old"]
    new = [row for row in rows if row["read_model_generation_id"] == "gold-new"]

    assert result.readable_generation_id == "gold-new"
    assert len(old) == 5
    assert {row["connection_id"] for row in old} == {f"legacy:{SUBSCRIPTION}"}
    assert sum(bool(row["active"]) for row in old) == 5
    assert len(new) == 1
    assert {row["connection_id"] for row in new} == {"demo"}
    assert sum(bool(row["active"]) for row in new) == 1
    assert not any(
        row["active"] and row["connection_id"].startswith("legacy:")
        for row in new
    )


def _day(day: int, minute: int = 0) -> str:
    return f"2026-09-{day:02d}T00:{minute:02d}:00Z"


def _reported(
    connection_id: str,
    kbs: tuple[str, ...],
    *,
    day: int,
) -> dict[str, list[dict]]:
    generation = f"generation-day-{day}"
    return _snapshot(
        connection_id,
        generation=generation,
        findings=[
            _finding(
                kb,
                connection_id,
                generation=generation,
                observed_at=_day(day),
            )
            for kb in kbs
        ],
    )


def _scan_step(day: int, datasets: dict[str, list[dict]], *, previous=None):
    return materialize_temporal_exposure_tables(
        temporal_products_from_legacy(
            datasets,
            generation_id=f"generation-day-{day}",
            ingested_at=_day(day, 5),
        ),
        existing_rows=() if previous is None else previous.all_observation_rows,
    )


@pytest.mark.parametrize(
    "seen_on_current_connection_first",
    [True, False],
    ids=["seen-on-both", "seen-only-on-old"],
)
def test_unscanned_connection_findings_close_once_no_scope_reports_them(
    seen_on_current_connection_first: bool,
) -> None:
    materialized = _scan_step(11, _reported("conn-old", ("KB1", "KB2"), day=11))
    if seen_on_current_connection_first:
        materialized = _scan_step(
            12,
            _reported("demo", ("KB1", "KB2"), day=12),
            previous=materialized,
        )
    earlier_rows = {
        row["observation_id"]: row for row in materialized.all_observation_rows
    }

    datasets = _reported("demo", ("KB1",), day=13)
    materialized = _scan_step(13, datasets, previous=materialized)
    gold_datasets = _gold_datasets(datasets, materialized)
    projection = project_exposure_gold(
        gold_datasets,
        generation_id="gold-current",
        projected_at=_day(13, 5),
    )
    reconcile_exposure_gold(gold_datasets, projection)

    assert [row["weakness_id"] for row in materialized.current_rows] == ["KB1"]
    assert materialized.current_rows[0]["first_detected_at"] == _day(11)
    refreshed_rows = {
        row["observation_id"]: row for row in materialized.all_observation_rows
    }
    assert all(
        refreshed_rows[observation_id] == row
        for observation_id, row in earlier_rows.items()
    )
    assert [
        (fact["weakness_id"], fact["connection_id"]) for fact in projection.facts
    ] == [("KB1", "demo")]


def _healthy_empty(connection_id: str, *, day: int) -> dict[str, list[dict]]:
    return _snapshot(
        connection_id,
        generation=f"generation-day-{day}",
        completeness="healthy-empty",
    )


def _partial(connection_id: str, *, day: int) -> dict[str, list[dict]]:
    return _snapshot(
        connection_id,
        generation=f"generation-day-{day}",
        completeness="partial",
        status="partial",
    )


def _project_gold(datasets, materialized, *, from_index: bool):
    """Project Gold from full history rows or from the provenance index."""

    gold_datasets = _gold_datasets(datasets, materialized)
    index = None
    if from_index:
        index = ExposureProvenanceIndex.from_observation_rows(
            materialized.all_observation_rows,
            generation_id=materialized.current_rows[0]["projection_generation_id"],
        )
    projection = project_exposure_gold(
        gold_datasets,
        generation_id="gold-current",
        projected_at=_day(13, 5),
        provenance_index=index,
    )
    return gold_datasets, projection, index


def _observation_id(materialized, *, connection_id: str, kb: str) -> str:
    (observation_id,) = [
        row["observation_id"]
        for row in materialized.all_observation_rows
        if row["connection_id"] == connection_id and row["weakness_id"] == kb
    ]
    return observation_id


@pytest.mark.parametrize("from_index", [False, True], ids=["history", "index"])
@pytest.mark.parametrize("leftover_connection", ["conn-old", "demo"])
def test_reconciliation_rejects_leftover_finding(
    leftover_connection: str,
    from_index: bool,
) -> None:
    # With the leftover on ``demo`` itself, every provenance candidate would be
    # excluded; selection must fall back and leave the gate failing.
    unfiltered = _scan_step(
        11,
        _reported(leftover_connection, ("KB1", "KB2"), day=11),
    )
    gold_datasets, projection, index = _project_gold(
        _healthy_empty("demo", day=13),
        unfiltered,
        from_index=from_index,
    )

    with pytest.raises(ValueError, match="authoritative_patch_snapshot"):
        reconcile_exposure_gold(gold_datasets, projection, index)


def test_non_authoritative_sibling_preserves_unscanned_connection_findings() -> None:
    historical = _scan_step(11, _reported("conn-old", ("KB1", "KB2"), day=11))
    datasets = _merge_snapshots(
        _healthy_empty("demo", day=13),
        _partial("connection-b", day=13),
    )
    materialized = _scan_step(13, datasets, previous=historical)

    assert [row["weakness_id"] for row in materialized.current_rows] == [
        "KB1",
        "KB2",
    ]
    assert all(row["active"] for row in materialized.current_rows)
    gold_datasets = _gold_datasets(datasets, materialized)
    projection = project_exposure_gold(
        gold_datasets,
        generation_id="gold-current",
        projected_at=_day(13, 5),
    )
    reconcile_exposure_gold(gold_datasets, projection)


def test_unscanned_subscription_keeps_its_findings() -> None:
    history_datasets = _reported("conn-old", ("KB1", "KB2"), day=11)
    other_subscription_finding = {
        **_finding(
            "KB3",
            "conn-old",
            generation="generation-day-11",
            observed_at=_day(11),
        ),
        "subscription_id": "sub-b",
        "target_resource_id": TARGET.replace(SUBSCRIPTION, "sub-b"),
    }
    history_datasets["silver_patch_findings"] = [
        *history_datasets["silver_patch_findings"],
        other_subscription_finding,
    ]
    historical = _scan_step(11, history_datasets)
    assert len(historical.current_rows) == 3

    datasets = _healthy_empty("demo", day=13)
    materialized = _scan_step(13, datasets, previous=historical)

    assert [
        (row["subscription_id"], row["weakness_id"], row["active"])
        for row in materialized.current_rows
    ] == [("sub-b", "KB3", True)]
    gold_datasets = _gold_datasets(datasets, materialized)
    projection = project_exposure_gold(
        gold_datasets,
        generation_id="gold-current",
        projected_at=_day(13, 5),
    )
    assert [fact["weakness_id"] for fact in projection.facts if fact["active"]] == [
        "KB3"
    ]
    reconcile_exposure_gold(gold_datasets, projection)


def _partial_sibling_history():
    old = _scan_step(11, _reported("conn-old", ("KB1", "KB2"), day=11))
    return _scan_step(12, _reported("demo", ("KB1", "KB2"), day=12), previous=old)


def _partial_sibling_datasets() -> dict[str, list[dict]]:
    return _merge_snapshots(
        _reported("demo", ("KB1",), day=13),
        _partial("connection-b", day=13),
    )


def test_preserved_key_is_attributed_to_the_evidence_that_keeps_it_open() -> None:
    historical = _partial_sibling_history()
    datasets = _partial_sibling_datasets()
    materialized = _scan_step(13, datasets, previous=historical)

    assert [
        (row["weakness_id"], row["active"]) for row in materialized.current_rows
    ] == [("KB1", True), ("KB2", True)]
    gold_datasets, projection, _index = _project_gold(
        datasets,
        materialized,
        from_index=False,
    )
    facts = {fact["weakness_id"]: fact for fact in projection.facts}
    assert len(projection.facts) == 2
    assert facts["KB1"]["connection_id"] == "demo"
    assert facts["KB2"]["connection_id"] == "conn-old"
    assert facts["KB2"]["source_observation_id"] == _observation_id(
        historical,
        connection_id="conn-old",
        kb="KB2",
    )
    reconcile_exposure_gold(gold_datasets, projection)


def test_unscanned_connection_findings_close_on_the_publication_path() -> None:
    historical = _scan_step(11, _reported("conn-old", ("KB1", "KB2"), day=11))
    datasets = _reported("demo", ("KB1",), day=13)
    slim = materialize_temporal_exposure_tables_slim(
        temporal_products_from_legacy(
            datasets,
            generation_id="generation-day-13",
            ingested_at=_day(13, 5),
        ),
        history=load_slim_exposure_history(
            [list(historical.all_observation_rows)],
            generation_id="generation-day-13",
        ),
    )
    gold_datasets = {**datasets, "gold_exposure_current": list(slim.current_rows)}
    projection = project_exposure_gold(
        gold_datasets,
        generation_id="gold-current",
        projected_at=_day(13, 5),
        provenance_index=slim.provenance,
    )

    reconcile_exposure_gold(gold_datasets, projection, slim.provenance)
    assert [row["weakness_id"] for row in slim.current_rows] == ["KB1"]
    assert [
        (fact["weakness_id"], fact["connection_id"]) for fact in projection.facts
    ] == [("KB1", "demo")]


def test_preserved_key_attribution_matches_on_the_slim_path() -> None:
    historical = _partial_sibling_history()
    datasets = _partial_sibling_datasets()
    materialized = _scan_step(13, datasets, previous=historical)
    history = load_slim_exposure_history(
        [list(historical.all_observation_rows)],
        generation_id="generation-day-13",
    )
    slim = materialize_temporal_exposure_tables_slim(
        temporal_products_from_legacy(
            datasets,
            generation_id="generation-day-13",
            ingested_at=_day(13, 5),
        ),
        history=history,
    )

    assert slim.current_rows == materialized.current_rows
    slim_datasets = {**datasets, "gold_exposure_current": list(slim.current_rows)}
    slim_projection = project_exposure_gold(
        slim_datasets,
        generation_id="gold-current",
        projected_at=_day(13, 5),
        provenance_index=slim.provenance,
    )
    reconcile_exposure_gold(slim_datasets, slim_projection, slim.provenance)
    _gold_datasets_full, projection, _index = _project_gold(
        datasets,
        materialized,
        from_index=False,
    )
    assert slim_projection.as_tables() == projection.as_tables()


@pytest.mark.parametrize("from_index", [False, True], ids=["history", "index"])
def test_dropped_legacy_observation_is_never_chosen_as_provenance(
    from_index: bool,
) -> None:
    legacy_connection = f"legacy:{SUBSCRIPTION}"
    sibling = _scan_step(11, _reported("connection-b", ("KB1",), day=11))
    historical = _scan_step(
        12,
        {
            "silver_patch_findings": [
                _finding(
                    "KB1",
                    legacy_connection,
                    generation="generation-day-12",
                    observed_at=_day(12),
                )
            ]
        },
        previous=sibling,
    )
    datasets = _merge_snapshots(
        _snapshot(
            "demo",
            generation="generation-day-13",
            completeness="healthy-empty",
            replaces_legacy_connection_id=legacy_connection,
        ),
        _partial("connection-b", day=13),
    )
    materialized = _scan_step(13, datasets, previous=historical)

    assert [
        (row["weakness_id"], row["active"]) for row in materialized.current_rows
    ] == [("KB1", True)]
    gold_datasets, projection, index = _project_gold(
        datasets,
        materialized,
        from_index=from_index,
    )
    assert [
        (fact["connection_id"], fact["source_observation_id"])
        for fact in projection.facts
    ] == [
        (
            "connection-b",
            _observation_id(sibling, connection_id="connection-b", kb="KB1"),
        )
    ]
    reconcile_exposure_gold(gold_datasets, projection, index)
