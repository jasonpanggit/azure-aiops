from __future__ import annotations

import pytest

from fabric_pipelines.exposure_history_slim import (
    EXPOSURE_HISTORY_MODE_ENV,
    ExposureHistoryShadowMismatch,
    assert_shadow_gold_matches,
    assert_slim_matches_legacy_temporal,
    load_slim_exposure_history,
    materialize_temporal_exposure_tables_slim,
    resolve_exposure_history_mode,
)
from fabric_pipelines.vulnerability_pipeline import (
    load_exposure_observation_history,
    materialize_temporal_exposure_tables,
)
from intelligence.vulnerability.exposure_projection import (
    AumLegacyRetirementCoverage,
    project_exposure_gold,
)
from intelligence.vulnerability.exposure_provenance import ExposureProvenanceIndex
from tests.exposure_history_slim_support import (
    GENERATION,
    GOLD_GENERATION,
    PROJECTED_AT,
    iso,
    observation,
    persisted_rows,
    projection_of,
    random_scenario,
    run_legacy,
    run_slim,
)


def _assert_equivalent(persisted, projection, *, extra=None, projected_at=PROJECTED_AT):
    legacy = run_legacy(persisted, projection, extra=extra, projected_at=projected_at)
    slim = run_slim(persisted, projection, extra=extra, projected_at=projected_at)
    assert slim == legacy
    return legacy


def _base_history():
    rows = []
    for key in range(6):
        rows += [
            observation(key, event_time=iso(1), ingested_at=iso(1), sequence="9"),
            observation(key, event_time=iso(2), ingested_at=iso(2), sequence="10",
                        generation="g-2"),
            observation(key, event="resolved", event_time=iso(3), ingested_at=iso(3),
                        succeeded=True),
            observation(key, event="reintroduced", event_time=iso(4), ingested_at=iso(4)),
        ]
    return persisted_rows(rows)


def test_mode_flag_defaults_to_legacy_and_rejects_unknown_values() -> None:
    assert resolve_exposure_history_mode({}) == "legacy"
    assert resolve_exposure_history_mode({EXPOSURE_HISTORY_MODE_ENV: " Slim "}) == "slim"
    assert resolve_exposure_history_mode({EXPOSURE_HISTORY_MODE_ENV: "shadow"}) == "shadow"
    with pytest.raises(ValueError, match=EXPOSURE_HISTORY_MODE_ENV):
        resolve_exposure_history_mode({EXPOSURE_HISTORY_MODE_ENV: "fast"})


def test_duplicates_versions_future_rows_and_reintroductions() -> None:
    persisted = _base_history()
    persisted.append(dict(persisted[3]))
    persisted.append({**persisted[5], "ingested_at": iso(9), "source_generation": "retry"})
    future = observation(2, event_time=iso(400), ingested_at=iso(400), generation="g-9")
    persisted += persisted_rows([future])
    incoming = projection_of(
        [
            observation(1, event_time=iso(10), ingested_at=PROJECTED_AT,
                        generation=GENERATION),
            observation(2, event_time=iso(400), ingested_at=iso(400), generation="g-9"),
            observation(70, event_time=None, ingested_at=PROJECTED_AT,
                        generation=GENERATION),
        ]
    )
    outcome = _assert_equivalent(persisted, incoming)
    assert outcome[0] == "ok"
    assert len(outcome[2]) == 7
    assert any(row["reintroduction_count"] for row in outcome[2])
    assert len(outcome[3]["gold_exposure_facts"]) >= 7


def test_unknown_first_detection_and_empty_history() -> None:
    persisted = persisted_rows(
        [
            observation(1, event_time=None, ingested_at=iso(1)),
            observation(1, event_time=iso(2), ingested_at=iso(2)),
        ]
    )
    incoming = projection_of(
        [observation(1, event_time=iso(3), ingested_at=PROJECTED_AT, generation=GENERATION)]
    )
    outcome = _assert_equivalent(persisted, incoming)
    assert outcome[2][0]["first_detection_quality"] == "unknown"
    assert _assert_equivalent([], incoming)[0] == "ok"
    empty = _assert_equivalent([], projection_of([]))
    assert empty[0] == "ok" and empty[1] == empty[2] == ()


def test_nothing_visible_before_projected_at() -> None:
    _assert_equivalent(_base_history(), projection_of([]), projected_at=iso(0))


def test_conflicting_content_errors_match() -> None:
    persisted = _base_history()
    visible = {**persisted[0], "title": "tampered"}
    for rows in ([*persisted, visible], [visible, *persisted]):
        assert _assert_equivalent(rows, projection_of([]))[0] == "error"
    colliding = observation(0, event_time=iso(1), ingested_at=PROJECTED_AT,
                            generation=GENERATION, sequence="9", title="different")
    outcome = _assert_equivalent(persisted, projection_of([colliding]))
    assert outcome[0] == "error"
    assert "Conflicting immutable" in outcome[2]


def test_conflict_only_in_a_future_row_matches_legacy() -> None:
    persisted = _base_history()
    future = {**persisted[0], "ingested_at": iso(500), "title": "tampered"}
    for rows in ([*persisted, future], [future, *persisted]):
        for incoming in (
            projection_of([]),
            projection_of(
                [observation(0, event_time=iso(1), ingested_at=PROJECTED_AT,
                             generation=GENERATION, sequence="9")]
            ),
        ):
            _assert_equivalent(rows, incoming)


def test_corrupt_persisted_row_is_still_rejected_once() -> None:
    persisted = _base_history()
    persisted[4] = {**persisted[4], "payload_json": '{"tampered":true}'}
    outcome = _assert_equivalent(persisted, projection_of([]))
    assert outcome[0] == "error"
    assert "payload" in outcome[2]


def test_provenance_ties_equal_and_ambiguous() -> None:
    same = [
        observation(1, connection="conn-a", event_time=iso(1), ingested_at=iso(1),
                    sequence="1", operation="op-a"),
        observation(1, connection="CONN-A", event_time=iso(1), ingested_at=iso(1),
                    sequence="1", operation="op-b"),
    ]
    assert _assert_equivalent(persisted_rows(same), projection_of([]))[0] == "ok"
    ambiguous = [
        *same[:1],
        observation(1, connection="conn-a", event_time=iso(1), ingested_at=iso(1),
                    sequence="1", operation="op-c", payload={"severity": "Low"}),
    ]
    outcome = _assert_equivalent(persisted_rows(ambiguous), projection_of([]))
    assert outcome[0] == "error" and "ambiguous" in outcome[2]
    two_connections = [
        same[0],
        observation(1, connection="conn-b", event_time=iso(1), ingested_at=iso(1),
                    sequence="1", operation="op-d"),
    ]
    assert _assert_equivalent(persisted_rows(two_connections), projection_of([]))[0] == "error"


def test_provenance_prefers_the_current_generation_and_orders_as_plain_strings() -> None:
    rows = [
        # Plain string order ranks "9" above "10" for provenance, while replay
        # ranks "10" above "9": both algorithms must keep each quirk.
        observation(1, event_time=iso(1), ingested_at=iso(1), sequence="9",
                    connection="conn-a", operation="o1", title="nine"),
        observation(1, event_time=iso(1), ingested_at=iso(1), sequence="10",
                    connection="conn-a", operation="o2", title="ten"),
        observation(2, event_time=iso(5), ingested_at=iso(5), connection="conn-a",
                    generation=GENERATION, operation="o3", title="current"),
        observation(2, event_time=iso(8), ingested_at=iso(8), connection="conn-b",
                    generation="g-old", operation="o4", title="later-old"),
    ]
    outcome = _assert_equivalent(persisted_rows(rows), projection_of([]))
    titles = {row["finding_title"] for row in outcome[3]["gold_exposure_facts"]}
    assert {"nine", "current"} <= titles and "ten" not in titles


def _aum_scenario():
    scope = ("tenant-a", "sub-a", "snapshot-1")

    def aum(key, connection, days, *, generation):
        return observation(
            key,
            family="azure_update_manager_missing",
            kind="kb",
            connection=connection,
            event_time=iso(days),
            ingested_at=iso(days),
            generation=generation,
            operation=f"aum-{key}-{connection}-{days}",
            payload={"severity": "Critical", "recommendation": connection},
        )

    history = []
    for key in range(8):
        history.append(aum(key, "legacy:sub-a", 1, generation="g-old"))
        history.append(aum(key, "snapshot-1", 2, generation="g-old"))
        history.append(aum(key, "snapshot-1", 3, generation="g-old"))
    incoming = [aum(key, "snapshot-1", 20, generation=GENERATION) for key in range(0, 8, 2)]
    projection = projection_of(
        incoming,
        aum_snapshot_scopes=frozenset({scope}),
        authoritative_aum_scopes=frozenset({scope}),
        authoritative_aum_current_keys=frozenset(
            (*scope, item.current_key) for item in incoming
        ),
        aum_legacy_retirement_coverage=AumLegacyRetirementCoverage(
            fully_authoritative_subscriptions=frozenset({("tenant-a", "sub-a")})
        ),
    )
    extra = {
        "metadata_patch_snapshot": [
            {
                "tenant_id": "tenant-a",
                "subscription_id": "sub-a",
                "connection_id": "snapshot-1",
                "ingestion_run_id": GENERATION,
                "status": "succeeded",
                "completeness": "complete",
                "freshness": "fresh",
            }
        ],
        "silver_patch_snapshot_findings": [
            {
                "tenant_id": "tenant-a",
                "subscription_id": "sub-a",
                "connection_id": "snapshot-1",
                "ingestion_run_id": GENERATION,
                "target_resource_id": item.target_id,
                "kb_id": item.weakness_id,
                "status": "missing",
            }
            for item in incoming
        ],
    }
    return persisted_rows(history), projection, extra


def test_aum_authoritative_and_legacy_retired_scopes() -> None:
    persisted, projection, extra = _aum_scenario()
    outcome = _assert_equivalent(persisted, projection, extra=extra)
    assert outcome[0] == "ok"
    # Replay filtered legacy-retired history, so current has fewer keys than the
    # unfiltered provenance history knows about.
    connections = {row["connection_id"] for row in outcome[3]["gold_exposure_facts"]}
    assert connections == {"snapshot-1"}
    _assert_equivalent(persisted, projection)


def test_aum_authoritative_scope_without_connection_membership() -> None:
    """Finding B: provenance sees retired legacy rows that replay excluded."""
    persisted, projection, _ = _aum_scenario()
    outcome = _assert_equivalent(persisted, projection, extra={})
    legacy_connections = {row["connection_id"] for row in outcome[3]["gold_exposure_facts"]}
    # No authoritative membership => unfiltered provenance may pick any
    # connection; the slim path must reproduce exactly the legacy choice.
    assert legacy_connections


@pytest.mark.parametrize("seed", range(40))
def test_seeded_random_histories_match_legacy(seed: int) -> None:
    persisted, projection = random_scenario(seed)
    _assert_equivalent(persisted, projection)


def test_seeded_random_histories_are_not_vacuous() -> None:
    outcomes = [
        run_legacy(*random_scenario(seed)) for seed in range(40)
    ]
    assert sum(item[0] == "ok" for item in outcomes) >= 10
    assert any(
        item[0] == "ok" and item[2] and item[3]["gold_exposure_facts"] for item in outcomes
    )


def test_streaming_is_independent_of_batch_boundaries_and_row_order() -> None:
    persisted, projection = random_scenario(3)
    reference = run_slim(persisted, projection)
    assert run_slim(list(reversed(persisted)), projection)[0] == reference[0]
    history = load_slim_exposure_history(
        [[row] for row in persisted], generation_id=GENERATION, visible_until=PROJECTED_AT
    )
    again = materialize_temporal_exposure_tables_slim(projection, history=history)
    if reference[0] == "ok":
        assert again.current_rows == reference[2]


def test_history_digest_is_order_independent_and_content_sensitive() -> None:
    persisted = _base_history()

    def digest(rows):
        history = load_slim_exposure_history(
            [rows], generation_id=GENERATION, visible_until=PROJECTED_AT
        )
        return history.provenance.history_digest

    assert digest(persisted) == digest(list(reversed(persisted)))
    changed = [*persisted, *persisted_rows(
        [observation(900, event_time=iso(1), ingested_at=iso(1))]
    )]
    assert digest(changed) != digest(persisted)


def test_provenance_index_round_trips_through_checkpoint_rows() -> None:
    persisted, projection, extra = _aum_scenario()
    history = load_slim_exposure_history(
        [persisted], generation_id=GENERATION, visible_until=PROJECTED_AT
    )
    materialized = materialize_temporal_exposure_tables_slim(projection, history=history)
    restored = ExposureProvenanceIndex.from_rows(
        list(materialized.provenance.to_rows())
    )
    assert restored.history_digest == materialized.provenance.history_digest
    assert restored.source_coordinates == materialized.provenance.source_coordinates
    datasets = {**extra, "gold_exposure_current": list(materialized.current_rows)}
    first = project_exposure_gold(
        datasets, generation_id=GOLD_GENERATION, projected_at=PROJECTED_AT,
        provenance_index=materialized.provenance,
    )
    second = project_exposure_gold(
        datasets, generation_id=GOLD_GENERATION, projected_at=PROJECTED_AT,
        provenance_index=restored,
    )
    assert first.as_tables() == second.as_tables()
    # A legacy checkpoint's full rows rebuild an equivalent index.
    rebuilt = ExposureProvenanceIndex.from_observation_rows(
        _legacy_all_rows(persisted, projection),
        generation_id=GENERATION,
    )
    assert rebuilt.history_digest == restored.history_digest


def _legacy_all_rows(persisted, projection):
    history = load_exposure_observation_history(
        [persisted], visible_until=PROJECTED_AT
    )
    return materialize_temporal_exposure_tables(
        projection, history=history
    ).all_observation_rows


def test_provenance_index_rejects_a_foreign_generation_and_bad_rows() -> None:
    persisted, _ = random_scenario(1)
    history = load_slim_exposure_history(
        [persisted], generation_id=GENERATION, visible_until=PROJECTED_AT
    )
    index = history.provenance.freeze()
    key = next(iter(index._families))
    with pytest.raises(ValueError, match="different projection generation"):
        index.select(key[0], key[1], authoritative_connection=None,
                     projection_generation="other")
    with pytest.raises(ValueError, match="contract"):
        ExposureProvenanceIndex.from_rows([{"type": "header", "contract": "x"}])


def test_shadow_helpers_pass_on_equal_and_fail_without_row_data() -> None:
    persisted, projection = next(
        scenario
        for scenario in map(random_scenario, range(40))
        if run_legacy(*scenario)[0] == "ok"
    )
    legacy = materialize_temporal_exposure_tables(
        projection,
        history=load_exposure_observation_history([persisted], visible_until=PROJECTED_AT),
    )
    slim = materialize_temporal_exposure_tables_slim(
        projection,
        history=load_slim_exposure_history(
            [persisted], generation_id=GENERATION, visible_until=PROJECTED_AT
        ),
    )
    assert_slim_matches_legacy_temporal(
        legacy.observation_rows, legacy.current_rows, slim
    )
    tampered = [dict(row) for row in legacy.current_rows]
    tampered[0]["observation_count"] += 1
    with pytest.raises(ExposureHistoryShadowMismatch) as raised:
        assert_slim_matches_legacy_temporal(
            legacy.observation_rows, tampered, slim
        )
    message = str(raised.value)
    assert "gold_exposure_current" in message and "1 changed" in message
    assert tampered[0]["current_key"] not in message
    assert tampered[0]["target_id"] not in message


def test_shadow_gold_comparison_matches_and_detects_a_difference() -> None:
    persisted, projection, extra = _aum_scenario()
    legacy = materialize_temporal_exposure_tables(
        projection,
        history=load_exposure_observation_history([persisted], visible_until=PROJECTED_AT),
    )
    slim = materialize_temporal_exposure_tables_slim(
        projection,
        history=load_slim_exposure_history(
            [persisted], generation_id=GENERATION, visible_until=PROJECTED_AT
        ),
    )
    datasets = {
        **extra,
        "gold_exposure_current": list(legacy.current_rows),
        "silver_exposure_observations": list(legacy.all_observation_rows),
    }
    assert_shadow_gold_matches(
        datasets, slim.provenance, generation_id=GOLD_GENERATION, projected_at=PROJECTED_AT
    )
    # An index missing the newest source observations diverges from full history.
    base = _base_history()
    base_projection = projection_of([])
    base_legacy = materialize_temporal_exposure_tables(
        base_projection,
        history=load_exposure_observation_history([base], visible_until=PROJECTED_AT),
    )
    short = load_slim_exposure_history(
        [[row for row in base if row["ingested_at"] != iso(4)]],
        generation_id=GENERATION,
        visible_until=PROJECTED_AT,
    )
    short_index = materialize_temporal_exposure_tables_slim(
        base_projection, history=short
    ).provenance
    base_datasets = {
        "gold_exposure_current": list(base_legacy.current_rows),
        "silver_exposure_observations": list(base_legacy.all_observation_rows),
    }
    with pytest.raises(ExposureHistoryShadowMismatch) as raised:
        assert_shadow_gold_matches(
            base_datasets,
            short_index,
            generation_id=GOLD_GENERATION,
            projected_at=PROJECTED_AT,
        )
    assert "gold_exposure_facts" in str(raised.value)


def _memory_probe(mode: str, uri, rows: int):
    from tests.test_exposure_history_streaming import _probe, _probe_result

    return _probe_result(_probe(mode, uri, rows))


def test_slim_path_peak_memory_is_a_small_fraction_of_legacy(tmp_path) -> None:
    """>=300k x 30-column history, end to end including Gold projection."""
    import os

    rows = int(os.environ.get("AIOPS_EXPOSURE_MEMORY_ROWS", "300000"))
    assert rows >= 300_000
    uri = tmp_path / "silver_exposure_observations"
    assert _memory_probe("build", uri, rows) == {"built": rows}
    legacy = _memory_probe("legacy", uri, rows)
    slim = _memory_probe("slim", uri, rows)
    assert legacy["rows"] == slim["rows"]
    assert (legacy["current"], legacy["new"], legacy["facts"]) == (
        slim["current"],
        slim["new"],
        slim["facts"],
    )
    legacy_peak = legacy["peak"] - legacy["baseline"]
    slim_peak = slim["peak"] - slim["baseline"]
    print(
        f"legacy {legacy_peak / 2**20:.0f} MiB {legacy['seconds']}s, "
        f"slim {slim_peak / 2**20:.0f} MiB {slim['seconds']}s"
    )
    # The history-proportional part (load) is a small fraction; the rest of the
    # peak is the key-proportional Gold projection both paths share.
    assert slim["phases"]["load"] < 0.55 * legacy["phases"]["load"]
    assert slim_peak < 0.65 * legacy_peak
    assert slim["seconds"] < legacy["seconds"]


@pytest.mark.skipif(
    not __import__("os").environ.get("AIOPS_EXPOSURE_SLOW"),
    reason="4M-row bound test; set AIOPS_EXPOSURE_SLOW=1",
)
def test_slim_path_memory_is_bounded_at_four_million_rows() -> None:
    import resource
    import sys

    from fabric_pipelines.exposure_history_slim import SlimExposureHistory
    from fabric_pipelines.vulnerability_pipeline import _observation_fabric_row

    keys, runs = 28_000, 150
    history = SlimExposureHistory(generation_id=GENERATION)
    baseline = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    for run in range(runs):
        for key in range(keys):
            history.add(
                _observation_fabric_row(
                    observation(
                        key,
                        event_time=iso(run),
                        ingested_at=iso(run),
                        generation=f"g-{run}",
                        sequence=str(key % 9),
                        payload={"severity": "High", "pad": "x" * 600},
                    )
                )
            )
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = 1 if sys.platform == "darwin" else 1024
    used_gib = (peak - baseline) / divisor / 2**30
    assert history.visible_count == keys * runs
    assert used_gib < 3.5


def _compare_script():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "compare_exposure_history_modes.py"
    spec = importlib.util.spec_from_file_location("compare_exposure_history_modes", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_offline_compare_script_reports_equal_and_prints_no_row_data(
    tmp_path, capsys
) -> None:
    import json

    from fabric.schema_registry import schema_for
    from storage.delta_writer import DeltaWriteMode, DeltaWriter

    script = _compare_script()
    persisted, _ = random_scenario(11, keys=25)
    unique = list({row["observation_id"]: row for row in persisted}.values())
    table = tmp_path / "silver_exposure_observations"
    DeltaWriter().write(
        table,
        unique,
        mode=DeltaWriteMode.APPEND,
        key_columns=("resource_id",),
        schema=schema_for("silver_exposure_observations"),
        required_columns=None,
    )

    assert script.main(["--table-uri", str(table)]) == 0
    output = capsys.readouterr().out
    assert "EQUAL" in output
    assert not any(row["target_id"] in output for row in unique)
    assert not any(row["observation_id"] in output for row in unique)

    legacy_json, slim_json = tmp_path / "legacy.json", tmp_path / "slim.json"
    assert script.main(
        ["--table-uri", str(table), "--mode", "legacy", "--output", str(legacy_json)]
    ) == 0
    assert script.main(
        ["--table-uri", str(table), "--mode", "slim", "--output", str(slim_json)]
    ) == 0
    capsys.readouterr()
    assert script.main(["--compare", str(legacy_json), str(slim_json)]) == 0

    tampered = json.loads(slim_json.read_text())
    key = next(iter(tampered["key_digests"]["gold_exposure_current"]))
    tampered["key_digests"]["gold_exposure_current"][key] = "0" * 16
    slim_json.write_text(json.dumps(tampered))
    capsys.readouterr()
    assert script.main(["--compare", str(legacy_json), str(slim_json)]) == 1
    assert key in capsys.readouterr().out
