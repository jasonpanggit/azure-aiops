from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from fabric_pipelines.vulnerability_pipeline import (
    OBSERVATION_HISTORY_COLUMNS,
    _observation_fabric_row,
    load_exposure_observation_history,
    materialize_temporal_exposure_tables,
)
from intelligence.vulnerability.exposure_projection import (
    AumLegacyRetirementCoverage,
    ExposureTemporalProjection,
)
from storage.delta_writer import DeltaWriteMode, DeltaWriter
from tests.exposure_history_reference import (
    reference_materialize,
    reference_visible,
    synthetic_observation,
)

PROJECTED_AT = "2026-06-01T00:00:00Z"
OLD = "2026-05-01T00:00:00Z"
NEWER = "2026-05-15T00:00:00Z"
FUTURE = "2026-07-01T00:00:00Z"


def _projection(observations, **kwargs: Any) -> ExposureTemporalProjection:
    return ExposureTemporalProjection(
        observations=tuple(observations),
        current=(),
        generation_id="generation-new",
        **kwargs,
    )


def _history_rows() -> list[dict[str, Any]]:
    rows = []
    for index in range(60):
        rows.append(
            synthetic_observation(index, generation="g-old", ingested_at=OLD)
        )
    # A later resolution for part of the same current keys, plus unrelated events.
    for index in range(0, 60, 3):
        rows.append(
            synthetic_observation(
                index + 1000,
                generation="g-newer",
                ingested_at=NEWER,
                event="resolved",
            )
        )
    # Rows ingested after the source generation's projected_at.
    for index in range(2000, 2010):
        rows.append(
            synthetic_observation(index, generation="g-future", ingested_at=FUTURE)
        )
    persisted = [_observation_fabric_row(item) for item in rows]
    # Exact duplicate delivery of an observation (append retry), same content.
    persisted.append(dict(persisted[5]))
    persisted.append(
        {**persisted[7], "ingested_at": NEWER, "source_generation": "g-retry"}
    )
    return persisted


def _incoming():
    return [
        # Re-ingested identical evidence under a new generation.
        synthetic_observation(3, generation="generation-new", ingested_at=PROJECTED_AT),
        synthetic_observation(4, generation="generation-new", ingested_at=PROJECTED_AT),
        # Identical to a row that only exists after projected_at.
        synthetic_observation(
            2003, generation="generation-new", ingested_at=PROJECTED_AT
        ),
        # Brand new evidence, delivered twice in the same batch.
        synthetic_observation(
            5000, generation="generation-new", ingested_at=PROJECTED_AT
        ),
        synthetic_observation(
            5000, generation="generation-new", ingested_at=PROJECTED_AT
        ),
        synthetic_observation(
            5001,
            generation="generation-new",
            ingested_at=PROJECTED_AT,
            event="installed",
        ),
    ]


def _streamed(rows, projected_at: str):
    batches = [rows[start : start + 7] for start in range(0, len(rows), 7)]
    return load_exposure_observation_history(batches, visible_until=projected_at)


def _assert_same(expected, actual) -> None:
    assert actual.observation_rows == expected.observation_rows
    assert actual.current_rows == expected.current_rows
    assert actual.all_observation_rows == expected.all_observation_rows
    assert [list(row) for row in actual.all_observation_rows] == [
        list(row) for row in expected.all_observation_rows
    ]


def _compare(projection, persisted, projected_at: str = PROJECTED_AT) -> None:
    visible = reference_visible(persisted, projected_at)
    expected = reference_materialize(
        projection, existing_rows=visible, known_observation_rows=persisted
    )
    actual = materialize_temporal_exposure_tables(
        projection, history=_streamed(persisted, projected_at)
    )
    _assert_same(expected, actual)
    legacy = materialize_temporal_exposure_tables(
        projection, existing_rows=visible, known_observation_rows=persisted
    )
    _assert_same(expected, legacy)


def test_streamed_history_matches_reference_with_duplicates_and_future_rows() -> None:
    persisted = _history_rows()
    projection = _projection(_incoming())

    _compare(projection, persisted)

    expected = reference_materialize(
        projection,
        existing_rows=reference_visible(persisted, PROJECTED_AT),
        known_observation_rows=persisted,
    )
    # Guard against a vacuous comparison.
    assert len(expected.observation_rows) == 2
    assert len(expected.current_rows) > 10


def test_streamed_history_matches_reference_for_empty_and_missing_history() -> None:
    projection = _projection(_incoming())
    _compare(projection, [])
    empty = materialize_temporal_exposure_tables(
        projection, history=load_exposure_observation_history(())
    )
    assert len(empty.observation_rows) == 5


def test_streamed_history_matches_reference_with_nothing_visible() -> None:
    persisted = _history_rows()
    _compare(_projection(_incoming()), persisted, projected_at="2026-01-01T00:00:00Z")


def test_streamed_history_matches_reference_for_aum_snapshot_scopes() -> None:
    persisted = [
        _observation_fabric_row(
            synthetic_observation(
                index,
                generation="g-old",
                ingested_at=OLD,
                source_family="aum",
                connection_id="legacy:sub-a" if index % 2 else "snapshot-1",
            )
        )
        for index in range(40)
    ]
    incoming = [
        synthetic_observation(
            index,
            generation="generation-new",
            ingested_at=PROJECTED_AT,
            source_family="aum",
            connection_id="snapshot-1",
        )
        for index in range(0, 40, 4)
    ]
    scope = ("tenant-a", "sub-a", "snapshot-1")
    projection = _projection(
        incoming,
        aum_snapshot_scopes=frozenset({scope}),
        authoritative_aum_scopes=frozenset({scope}),
        aum_legacy_retirement_coverage=AumLegacyRetirementCoverage(
            fully_authoritative_subscriptions=frozenset({("tenant-a", "sub-a")})
        ),
    )
    _compare(projection, persisted)


@pytest.mark.parametrize("where", ["visible", "future"])
def test_conflicting_immutable_content_is_rejected_like_the_reference(
    where: str,
) -> None:
    persisted = _history_rows()
    target = persisted[3] if where == "visible" else persisted[-12]
    mutated = {**target, "title": "tampered"}
    incoming = _projection(
        [
            replace(
                synthetic_observation(
                    3 if where == "visible" else 2000,
                    generation="generation-new",
                    ingested_at=PROJECTED_AT,
                ),
            )
        ]
    )
    persisted[persisted.index(target)] = mutated
    visible = reference_visible(persisted, PROJECTED_AT)
    with pytest.raises(ValueError, match="Conflicting immutable") as expected:
        reference_materialize(
            incoming, existing_rows=visible, known_observation_rows=persisted
        )
    with pytest.raises(ValueError, match="Conflicting immutable") as actual:
        materialize_temporal_exposure_tables(
            incoming, history=_streamed(persisted, PROJECTED_AT)
        )
    assert str(actual.value) == str(expected.value)


def test_persisted_duplicate_with_conflicting_content_is_rejected() -> None:
    persisted = _history_rows()
    persisted.append({**persisted[2], "title": "tampered"})
    with pytest.raises(ValueError, match="Conflicting immutable"):
        _streamed(persisted, PROJECTED_AT)


def test_corrupt_persisted_row_still_fails_integrity_validation() -> None:
    persisted = _history_rows()
    persisted[4] = {**persisted[4], "payload_json": '{"tampered":true}'}
    with pytest.raises(ValueError, match="payload"):
        _streamed(persisted, PROJECTED_AT)


def test_history_must_not_be_combined_with_in_memory_rows() -> None:
    with pytest.raises(ValueError, match="either history"):
        materialize_temporal_exposure_tables(
            _projection([]),
            existing_rows=_history_rows(),
            history=load_exposure_observation_history(()),
        )


def test_stage_callbacks_report_the_same_counts_as_the_reference() -> None:
    persisted = _history_rows()
    projection = _projection(_incoming())
    seen: list[tuple[str, str, int]] = []
    materialize_temporal_exposure_tables(
        projection,
        history=_streamed(persisted, PROJECTED_AT),
        stage_callback=lambda *event: seen.append(event),
    )
    legacy: list[tuple[str, str, int]] = []
    materialize_temporal_exposure_tables(
        projection,
        existing_rows=reference_visible(persisted, PROJECTED_AT),
        known_observation_rows=persisted,
        stage_callback=lambda *event: legacy.append(event),
    )
    assert seen == legacy
    assert seen[-1] == ("temporal_immutable_checks", "completed", len(persisted))


def test_delta_row_batches_are_bounded_and_column_projected(tmp_path: Path) -> None:
    writer = DeltaWriter()
    uri = tmp_path / "Tables/silver_exposure_observations"
    rows = [
        _observation_fabric_row(
            synthetic_observation(index, generation="g", ingested_at=OLD)
        )
        for index in range(25)
    ]
    from fabric.schema_registry import schema_for

    writer.write(
        uri,
        rows,
        mode=DeltaWriteMode.APPEND,
        key_columns=("resource_id",),
        schema=schema_for("silver_exposure_observations"),
        required_columns=None,
        partition_by=("tenant_id",),
    )

    batches = list(
        writer.iter_row_batches(
            uri, columns=OBSERVATION_HISTORY_COLUMNS, batch_rows=10
        )
    )

    assert [len(batch) for batch in batches] == [10, 10, 5]
    assert set(batches[0][0]) == set(OBSERVATION_HISTORY_COLUMNS)
    # Partition columns are not stored in the data files but must be streamed.
    assert {row["tenant_id"] for batch in batches for row in batch} == {"tenant-a"}
    assert list(writer.iter_row_batches(tmp_path / "missing")) == []
    streamed = _streamed([row for batch in batches for row in batch], PROJECTED_AT)
    assert len(streamed.visible_rows) == 25


def _probe(mode: str, uri: Path, rows: int) -> subprocess.Popen[str]:
    root = Path(__file__).resolve().parents[1]
    return subprocess.Popen(
        [sys.executable, "-m", "tests.exposure_history_memory_probe", mode, str(uri), str(rows)],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(root / "src"), str(root)])},
        stdout=subprocess.PIPE,
        text=True,
    )


def _probe_result(process: subprocess.Popen[str]) -> dict[str, int]:
    output, _ = process.communicate(timeout=900)
    assert process.returncode == 0
    return json.loads(output.strip().splitlines()[-1])


@pytest.mark.ci_dedicated
def test_temporal_history_load_peak_memory_is_a_fraction_of_the_full_read(
    tmp_path: Path,
) -> None:
    """300k x 30-column history: streaming peak stays well under the old path."""
    rows = int(os.environ.get("AIOPS_EXPOSURE_MEMORY_ROWS", "300000"))
    uri = tmp_path / "silver_exposure_observations"
    assert _probe_result(_probe("build", uri, rows)) == {"built": rows}

    old_process = _probe("old", uri, rows)
    new_process = _probe("new", uri, rows)
    old, new = _probe_result(old_process), _probe_result(new_process)

    assert old["rows"] == new["rows"] == rows + 27_000
    assert (old["current"], old["new"]) == (new["current"], new["new"])
    old_peak = old["peak"] - old["baseline"]
    new_peak = new["peak"] - new["baseline"]
    print(f"old peak {old_peak / 2**20:.0f} MiB, new peak {new_peak / 2**20:.0f} MiB")
    assert new_peak < 0.6 * old_peak
    assert new_peak < 1.5 * 2**30
