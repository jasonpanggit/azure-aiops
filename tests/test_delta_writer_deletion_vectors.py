from __future__ import annotations

from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from deltalake import DeltaTable, write_deltalake
from deltalake.exceptions import DeltaProtocolError

import storage.delta_writer as delta_writer_module
from storage.delta_writer import (
    DeltaUnsupportedReaderFeatureError,
    DeltaWriteMode,
    DeltaWriter,
    _is_transient,
)

PAIR_SCHEMA = pa.schema(
    [
        pa.field("tenant_id", pa.string()),
        pa.field("subscription_id", pa.string()),
        pa.field("resource_id", pa.string()),
        pa.field("timestamp", pa.string()),
        pa.field("change_version", pa.string()),
        pa.field("ingestion_run_id", pa.string()),
    ]
)


def _row(resource_id: str, change_version: str = "v1") -> dict[str, Any]:
    return {
        "tenant_id": "tenant-1",
        "subscription_id": "sub-1",
        "resource_id": resource_id,
        "timestamp": "2026-12-13T00:00:00Z",
        "change_version": change_version,
        "ingestion_run_id": "run-1",
    }


@pytest.fixture
def dv_table(tmp_path: Path) -> str:
    """A Delta table carrying the deletionVectors reader feature, as Spark creates."""
    uri = str(tmp_path / "dv_table")
    write_deltalake(
        uri,
        pa.Table.from_pylist([_row("r0")], schema=PAIR_SCHEMA),
        configuration={"delta.enableDeletionVectors": "true"},
    )
    assert DeltaTable(uri).protocol().reader_features == ["deletionVectors"]
    return uri


def test_fixture_reproduces_the_live_scan_error(dv_table: str) -> None:
    with pytest.raises(DeltaProtocolError, match="reader features"):
        DeltaTable(dv_table).to_pyarrow_table()


def test_overwrite_of_a_deletion_vector_table_does_not_scan_and_replaces_rows(
    dv_table: str,
) -> None:
    writer = DeltaWriter()

    result = writer.write(
        dv_table,
        [_row("r1"), _row("r2")],
        mode=DeltaWriteMode.OVERWRITE,
        schema=PAIR_SCHEMA,
    )

    assert not result.skipped
    assert result.rows_added == 2
    table = DeltaTable(dv_table)
    assert table.version() == 1
    assert table.count() == 2
    assert table.protocol().reader_features == ["deletionVectors"]


def test_overwrite_logs_which_table_skipped_the_unchanged_check(
    dv_table: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING", logger=delta_writer_module.__name__):
        DeltaWriter().write(
            dv_table, [_row("r1")], mode=DeltaWriteMode.OVERWRITE, schema=PAIR_SCHEMA
        )

    assert "delta_overwrite_unchanged_check_skipped" in caplog.text
    assert dv_table in caplog.text


def test_overwrite_with_no_rows_clears_a_deletion_vector_table(dv_table: str) -> None:
    result = DeltaWriter().write(
        dv_table, [], mode=DeltaWriteMode.OVERWRITE, schema=PAIR_SCHEMA
    )

    assert result.rows_removed == 1
    assert DeltaTable(dv_table).count() == 0


def test_overwrite_still_skips_identical_rows_on_readable_tables(
    tmp_path: Path,
) -> None:
    uri = str(tmp_path / "plain")
    writer = DeltaWriter()
    writer.write(uri, [_row("r1")], mode=DeltaWriteMode.OVERWRITE, schema=PAIR_SCHEMA)

    again = writer.write(
        uri, [_row("r1")], mode=DeltaWriteMode.OVERWRITE, schema=PAIR_SCHEMA
    )

    assert again.skipped
    assert DeltaTable(uri).version() == 0


def test_overwrite_replaces_a_value_the_graph_cannot_hold_despite_equal_versions(
    tmp_path: Path,
) -> None:
    uri = str(tmp_path / "typed")
    writer = DeltaWriter()
    long = {**_row("r1"), "lineage_json": "x" * (delta_writer_module.GRAPH_STRING_MAX_BYTES + 1)}
    short = {**_row("r1"), "lineage_json": "{}"}
    writer.write(uri, [long], mode=DeltaWriteMode.OVERWRITE)

    rewritten = writer.write(uri, [short], mode=DeltaWriteMode.OVERWRITE)
    again = writer.write(uri, [short], mode=DeltaWriteMode.OVERWRITE)

    assert not rewritten.skipped
    assert again.skipped
    assert DeltaTable(uri).to_pyarrow_table().column("lineage_json").to_pylist() == ["{}"]


def test_non_reader_feature_protocol_errors_are_not_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uri = str(tmp_path / "plain")
    writer = DeltaWriter()
    writer.write(uri, [_row("r1")], mode=DeltaWriteMode.OVERWRITE, schema=PAIR_SCHEMA)

    def boom(self: DeltaTable) -> Any:
        raise DeltaProtocolError("writer features: {'x'} are not supported")

    monkeypatch.setattr(DeltaTable, "to_pyarrow_dataset", boom)

    with pytest.raises(DeltaProtocolError, match="writer features"):
        writer.write(
            uri, [_row("r1")], mode=DeltaWriteMode.OVERWRITE, schema=PAIR_SCHEMA
        )


def test_append_to_a_deletion_vector_table_fails_with_a_clear_non_retried_error(
    dv_table: str,
) -> None:
    sleeps: list[float] = []
    writer = DeltaWriter(sleep=sleeps.append)

    with pytest.raises(DeltaUnsupportedReaderFeatureError) as caught:
        writer.write(
            dv_table,
            [_row("r1")],
            mode=DeltaWriteMode.APPEND,
            key_columns=("resource_id",),
            schema=PAIR_SCHEMA,
        )

    message = str(caught.value)
    assert dv_table in message
    assert "deletionVectors" in message
    assert "enableDeletionVectors=false" in message
    assert sleeps == []
    assert DeltaTable(dv_table).version() == 0


def test_streaming_append_to_a_deletion_vector_table_fails_clearly(
    dv_table: str,
) -> None:
    writer = DeltaWriter()
    writer.APPEND_TARGET_STREAMING_THRESHOLD = 0

    with pytest.raises(DeltaUnsupportedReaderFeatureError, match="deletionVectors"):
        writer.write(
            dv_table,
            [_row("r1")],
            mode=DeltaWriteMode.APPEND,
            key_columns=("resource_id",),
            schema=PAIR_SCHEMA,
        )


def test_read_of_a_remote_style_deletion_vector_table_names_the_table(
    dv_table: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Local file URIs read parquet files directly; force the scan path used for
    # abfss:// OneLake URIs.
    monkeypatch.setattr(
        delta_writer_module,
        "urlparse",
        lambda _uri: type("Parsed", (), {"scheme": "abfss"})(),
    )

    with pytest.raises(DeltaUnsupportedReaderFeatureError, match="deletionVectors"):
        DeltaWriter().read(dv_table)


def test_unsupported_reader_feature_is_not_transient() -> None:
    assert not _is_transient(DeltaUnsupportedReaderFeatureError("t", "d"))


def test_merge_into_a_deletion_vector_table_still_commits(dv_table: str) -> None:
    result = DeltaWriter().write(
        dv_table,
        [_row("r0", "v2"), _row("r9")],
        mode=DeltaWriteMode.MERGE,
        schema=PAIR_SCHEMA,
    )

    assert result.rows_added == 1
    assert result.rows_changed == 1
