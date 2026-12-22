"""Bounded Delta scans for receipt-pinned Gold source verification."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from deltalake import DeltaTable

import storage.delta_writer as delta_writer_module
from fabric.schema_registry import schema_for
from ontology_discovery.maintenance_materialization import _normalize
from ontology_discovery.publisher import PublicationSafetyError
from storage.bounded_reads import BoundedReadLimitError
from storage.delta_writer import DeltaWriteMode, DeltaWriter
from tests.test_gold_verified_product_snapshot import _TABLE, _entity, _reader


def _batch(*rows: dict[str, Any]) -> pa.RecordBatch:
    return pa.RecordBatch.from_pylist(list(rows), schema=schema_for(_TABLE))


class _BatchDelta:
    def __init__(self, batches: list[pa.RecordBatch]) -> None:
        self.batches = batches
        self.calls: list[dict[str, Any]] = []
        self.yielded = 0
        self.closed = False
        self.after_read = None

    def read(self, *_args, **_kwargs):
        pytest.fail("unbounded Delta read attempted")

    def read_batches(
        self,
        uri: str,
        *,
        version: int,
        columns: tuple[str, ...],
        batch_size: int,
        max_files: int,
    ):
        self.calls.append(
            {
                "uri": uri,
                "version": version,
                "columns": columns,
                "batch_size": batch_size,
                "max_files": max_files,
            }
        )
        try:
            for batch in self.batches:
                self.yielded += 1
                yield batch
            if self.after_read is not None:
                self.after_read()
        finally:
            self.closed = True


def _bounded(reader, **overrides):
    options = {
        "max_rows": 20,
        "max_bytes": 100_000,
        "max_delta_decoded_bytes": 100_000,
        "max_delta_files": 3,
    }
    return reader.read_verified_snapshot(_TABLE, **{**options, **overrides})


def _with_batches(tmp_path: Path, rows: list[dict[str, Any]], *, overrides=None):
    reader, receipts, _legacy, pointer = _reader(
        tmp_path, rows=rows, product_overrides=overrides
    )
    delta = _BatchDelta([_batch(row) for row in rows])
    reader._delta = delta
    return reader, receipts, delta, pointer


def test_decoded_budget_is_aggregate_and_exact(tmp_path: Path) -> None:
    rows = [_entity(), {**_entity(), "name": "another"}]
    reader, _receipts, delta, _pointer = _with_batches(tmp_path, rows)
    limit = sum(batch.nbytes for batch in delta.batches)

    assert _bounded(reader, max_delta_decoded_bytes=limit).rows() == rows
    assert delta.calls[-1] == {
        "uri": "ontology/entities",
        "version": 3,
        "columns": tuple(schema_for(_TABLE).names),
        "batch_size": 3,
        "max_files": 3,
    }
    with pytest.raises(PublicationSafetyError, match="product_snapshot_decoded_limit"):
        _bounded(reader, max_delta_decoded_bytes=limit - 1)


def test_decoded_budget_stops_and_closes_before_later_batches(tmp_path: Path) -> None:
    rows = [_entity(), _entity(), _entity()]
    reader, _receipts, delta, _pointer = _with_batches(tmp_path, rows)

    with pytest.raises(PublicationSafetyError, match="product_snapshot_decoded_limit"):
        _bounded(reader, max_delta_decoded_bytes=delta.batches[0].nbytes - 1)
    assert delta.yielded == 1
    assert delta.closed


def test_json_output_budget_is_exact_for_multiple_utf8_rows(tmp_path: Path) -> None:
    rows = [_entity(), {**_entity(), "name": 'quoted "é"'}]
    reader, _receipts, _delta, _pointer = _with_batches(tmp_path, rows)
    encoded = json.dumps(
        [_normalize(row, _TABLE) for row in rows],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()

    assert _bounded(reader, max_rows=2, max_bytes=len(encoded)).rows() == rows
    with pytest.raises(PublicationSafetyError, match="product_snapshot_byte_limit"):
        _bounded(reader, max_bytes=len(encoded) - 1)


def test_json_output_limit_stops_before_later_batches(tmp_path: Path) -> None:
    rows = [_entity(), _entity(), _entity()]
    reader, _receipts, delta, _pointer = _with_batches(tmp_path, rows)
    one_row_bytes = len(json.dumps(
        [_normalize(rows[0], _TABLE)],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode())

    with pytest.raises(PublicationSafetyError, match="product_snapshot_byte_limit"):
        _bounded(reader, max_bytes=one_row_bytes)
    assert delta.yielded == 2
    assert delta.closed


def test_membership_preserves_duplicate_rows_and_is_order_independent(
    tmp_path: Path,
) -> None:
    rows = [_entity(), {**_entity(), "name": "another"}, _entity()]
    reader, _receipts, delta, _pointer = _with_batches(tmp_path, rows)
    delta.batches.reverse()

    assert _bounded(reader).rows() == list(reversed(rows))
    delta.batches[0] = _batch({**_entity(), "name": "changed"})
    with pytest.raises(PublicationSafetyError, match="product_readback_mismatch"):
        _bounded(reader)


def test_empty_snapshot_counts_json_brackets(tmp_path: Path) -> None:
    reader, _receipts, _delta, _pointer = _with_batches(tmp_path, [])

    assert _bounded(reader, max_bytes=2).rows() == []
    with pytest.raises(PublicationSafetyError, match="product_snapshot_byte_limit"):
        _bounded(reader, max_bytes=1)


def test_receipt_understating_rows_stops_before_later_batches(tmp_path: Path) -> None:
    rows = [_entity(), _entity(), _entity()]
    reader, _receipts, delta, _pointer = _with_batches(
        tmp_path, rows, overrides={"rows": 1}
    )

    with pytest.raises(PublicationSafetyError, match="product_readback_mismatch"):
        _bounded(reader)
    assert delta.yielded == 2
    assert delta.closed


def test_receipt_overstating_rows_is_rejected(tmp_path: Path) -> None:
    reader, _receipts, _delta, _pointer = _with_batches(
        tmp_path, [_entity()], overrides={"rows": 2}
    )
    with pytest.raises(PublicationSafetyError, match="product_readback_mismatch"):
        _bounded(reader)


def test_receipt_row_limit_fails_before_scan(tmp_path: Path) -> None:
    reader, _receipts, delta, _pointer = _with_batches(
        tmp_path, [_entity(), _entity()]
    )
    with pytest.raises(PublicationSafetyError, match="product_snapshot_row_limit"):
        _bounded(reader, max_rows=1)
    assert delta.calls == []


def test_bounded_snapshot_rechecks_pointer_and_receipt(tmp_path: Path) -> None:
    reader, receipts, delta, pointer = _with_batches(tmp_path, [_entity()])
    delta.after_read = lambda: setattr(pointer, "active_generation", "generation-2")
    with pytest.raises(PublicationSafetyError, match="product_snapshot_changed"):
        _bounded(reader)

    pointer.active_generation = "generation-1"
    previous = receipts.latest("generation-1")
    assert previous is not None
    delta.after_read = lambda: receipts.put(
        "generation-1",
        {
            "generation_id": "generation-1",
            "products": previous["products"],
        },
    )
    with pytest.raises(PublicationSafetyError, match="product_snapshot_changed"):
        _bounded(reader)


def test_missing_bounded_reader_never_uses_legacy_read(tmp_path: Path) -> None:
    reader, _receipts, delta, _pointer = _reader(tmp_path)
    with pytest.raises(PublicationSafetyError, match="product_snapshot_scan_unsupported"):
        _bounded(reader)
    assert delta.reads == []


def test_incompatible_bounded_reader_is_not_called(tmp_path: Path) -> None:
    reader, _receipts, _delta, _pointer = _reader(tmp_path)

    class _LegacyScanner:
        def read_batches(self, uri, *, version):
            pytest.fail("incompatible scanner was called")

    reader._delta = _LegacyScanner()
    with pytest.raises(PublicationSafetyError, match="product_snapshot_scan_unsupported"):
        _bounded(reader)


def test_variadic_scanner_cannot_claim_bounded_capability(tmp_path: Path) -> None:
    reader, _receipts, _delta, _pointer = _reader(tmp_path)

    class _VariadicScanner:
        def read_batches(self, *_args, **_kwargs):
            pytest.fail("unqualified scanner was called")

    reader._delta = _VariadicScanner()
    with pytest.raises(PublicationSafetyError, match="product_snapshot_scan_unsupported"):
        _bounded(reader)


def test_materialized_scan_result_is_rejected(tmp_path: Path) -> None:
    reader, _receipts, _delta, _pointer = _reader(tmp_path)

    class _MaterializingScanner:
        def read_batches(self, uri, *, version, columns, batch_size, max_files):
            return [_batch(_entity())]

    reader._delta = _MaterializingScanner()
    with pytest.raises(PublicationSafetyError, match="product_snapshot_scan_unsupported"):
        _bounded(reader)


def test_invalid_scan_batch_schema_fails_closed(tmp_path: Path) -> None:
    reader, _receipts, delta, _pointer = _with_batches(tmp_path, [_entity()])
    delta.batches = [pa.record_batch([pa.array(["value"])], names=["name"])]

    with pytest.raises(PublicationSafetyError, match="product_snapshot_scan_invalid"):
        _bounded(reader)
    assert delta.closed


def test_oversized_scan_batch_fails_closed(tmp_path: Path) -> None:
    reader, _receipts, delta, _pointer = _with_batches(tmp_path, [_entity()])
    delta.batches = [_batch(_entity(), _entity(), _entity())]

    with pytest.raises(PublicationSafetyError, match="product_snapshot_scan_invalid"):
        _bounded(reader)
    assert delta.closed


def test_reader_file_limit_is_reported_without_fallback(tmp_path: Path) -> None:
    reader, _receipts, _delta, _pointer = _reader(tmp_path)

    class _FileLimitScanner:
        def read_batches(self, uri, *, version, columns, batch_size, max_files):
            raise BoundedReadLimitError("private storage details")
            yield  # pragma: no cover

    reader._delta = _FileLimitScanner()
    with pytest.raises(PublicationSafetyError, match="product_snapshot_file_limit") as error:
        _bounded(reader)
    assert "private storage details" not in str(error.value)


def test_operational_scan_errors_are_sanitized(tmp_path: Path) -> None:
    reader, _receipts, _delta, _pointer = _reader(tmp_path)

    class _UnavailableScanner:
        def read_batches(self, uri, *, version, columns, batch_size, max_files):
            raise OSError("private storage details")
            yield  # pragma: no cover

    reader._delta = _UnavailableScanner()
    with pytest.raises(PublicationSafetyError, match="product_snapshot_scan_unavailable") as error:
        _bounded(reader)
    assert "private storage details" not in str(error.value)


def test_internal_scanner_type_error_is_not_misclassified(tmp_path: Path) -> None:
    reader, _receipts, _delta, _pointer = _reader(tmp_path)

    class _BrokenScanner:
        def read_batches(self, uri, *, version, columns, batch_size, max_files):
            raise TypeError("scanner implementation failed")
            yield  # pragma: no cover

    reader._delta = _BrokenScanner()
    with pytest.raises(TypeError, match="scanner implementation failed"):
        _bounded(reader)


@pytest.mark.parametrize(
    ("field", "limit"),
    [
        ("max_delta_decoded_bytes", 0),
        ("max_delta_decoded_bytes", True),
        ("max_delta_decoded_bytes", sys.maxsize),
        ("max_delta_decoded_bytes", None),
        ("max_delta_files", 0),
        ("max_delta_files", True),
        ("max_delta_files", sys.maxsize),
        ("max_delta_files", None),
    ],
)
def test_bounded_snapshot_requires_both_trusted_limits(
    tmp_path: Path, field: str, limit: object
) -> None:
    reader, _receipts, delta, _pointer = _with_batches(tmp_path, [_entity()])
    with pytest.raises(ValueError, match="positive integers"):
        _bounded(reader, **{field: limit})
    assert delta.calls == []


def test_delta_scan_reads_pinned_versions_and_caps_active_files(tmp_path: Path) -> None:
    table = tmp_path / "table"
    writer = DeltaWriter()
    first = writer.write(
        table, [{"id": "a", "name": "first"}],
        mode=DeltaWriteMode.OVERWRITE, required_columns=None,
    )
    writer.write(
        table, [{"id": "b", "name": "second"}],
        mode=DeltaWriteMode.APPEND, key_columns=("id",), required_columns=None,
    )
    latest = writer.version(table)
    assert latest is not None
    files = len(DeltaTable(str(table), version=latest).file_uris())
    assert files >= 2

    old = list(writer.read_batches(
        table, version=first.version, columns=("name",), batch_size=1, max_files=1
    ))
    current = list(writer.read_batches(
        table, version=latest, columns=("name",), batch_size=1, max_files=files
    ))
    assert [row for batch in old for row in batch.to_pylist()] == [{"name": "first"}]
    assert {row["name"] for batch in current for row in batch.to_pylist()} == {
        "first", "second"
    }
    assert all(batch.num_rows <= 1 for batch in current)
    with pytest.raises(BoundedReadLimitError, match="file"):
        list(writer.read_batches(
            table, version=latest, columns=("name",), batch_size=1, max_files=files - 1
        ))


def test_verified_snapshot_reads_historical_delta_version(tmp_path: Path, monkeypatch) -> None:
    table = tmp_path / "table"
    writer = DeltaWriter()
    row = _entity()
    first = writer.write(
        table, [row], mode=DeltaWriteMode.OVERWRITE,
        schema=schema_for(_TABLE), required_columns=None,
    )
    writer.write(
        table, [{**row, "name": "newer"}], mode=DeltaWriteMode.OVERWRITE,
        schema=schema_for(_TABLE), required_columns=None, skip_unchanged=False,
    )
    reader, _receipts, _delta, _pointer = _reader(
        tmp_path, rows=[row], product_overrides={"version": first.version}
    )
    reader._delta = writer
    reader._onelake.table_uri = lambda *_args: str(table)
    monkeypatch.setattr(writer, "read", lambda *_args, **_kwargs: pytest.fail("unbounded read"))

    snapshot = _bounded(reader)
    assert snapshot.table_version == first.version
    assert snapshot.rows() == [row]


def test_delta_scan_handles_empty_pinned_table(tmp_path: Path) -> None:
    table = tmp_path / "empty"
    writer = DeltaWriter()
    result = writer.write(
        table, [], mode=DeltaWriteMode.OVERWRITE,
        schema=pa.schema([pa.field("name", pa.string())]), required_columns=None,
    )
    assert result.version is not None
    batches = writer.read_batches(
        table, version=result.version, columns=("name",), batch_size=1, max_files=1
    )
    assert [row for batch in batches for row in batch.to_pylist()] == []


def test_delta_scan_reconstructs_partition_columns(tmp_path: Path) -> None:
    table = tmp_path / "partitioned"
    writer = DeltaWriter()
    result = writer.write(
        table,
        [{"id": "a", "region": "east"}, {"id": "b", "region": "west"}],
        mode=DeltaWriteMode.OVERWRITE,
        partition_by=("region",),
        required_columns=None,
    )
    assert result.version is not None
    batches = writer.read_batches(
        table, version=result.version, columns=("id", "region"), batch_size=1, max_files=2
    )
    rows = [row for batch in batches for row in batch.to_pylist()]
    assert sorted(rows, key=lambda row: row["id"]) == [
        {"id": "a", "region": "east"},
        {"id": "b", "region": "west"},
    ]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("version", -1),
        ("version", True),
        ("version", None),
        ("version", sys.maxsize),
        ("batch_size", 0),
        ("batch_size", True),
        ("max_files", 0),
        ("max_files", True),
    ],
)
def test_delta_scan_rejects_invalid_limits_before_access(
    tmp_path: Path, field: str, value: object
) -> None:
    options = {
        "version": 0,
        "columns": ("name",),
        "batch_size": 1,
        "max_files": 1,
    }
    options[field] = value
    with pytest.raises(ValueError):
        list(DeltaWriter().read_batches(tmp_path / "missing", **options))


def test_file_limit_is_checked_before_constructing_arrow_dataset(monkeypatch) -> None:
    class _Table:
        def __init__(self, uri, *, version, storage_options):
            pass

        @staticmethod
        def is_deltatable(uri, *, storage_options):
            return True

        def file_uris(self):
            return ["one", "two"]

        def to_pyarrow_dataset(self):
            pytest.fail("Arrow fragments must not be constructed over the file limit")

    monkeypatch.setattr(delta_writer_module, "DeltaTable", _Table)
    with pytest.raises(BoundedReadLimitError, match="file"):
        list(DeltaWriter().read_batches(
            "remote://table", version=0, columns=("name",), batch_size=1, max_files=1
        ))


def test_delta_scan_disables_prefetch_and_uses_buffered_parquet(monkeypatch) -> None:
    observed: dict[str, Any] = {}

    class _Dataset:
        def scanner(self, **kwargs):
            observed.update(kwargs)
            return self

        def to_batches(self):
            return iter([pa.record_batch([pa.array(["value"])], names=["name"])])

    class _Table:
        def __init__(self, uri, *, version, storage_options):
            observed["version"] = version

        @staticmethod
        def is_deltatable(uri, *, storage_options):
            return True

        def file_uris(self):
            return ["one-file"]

        def to_pyarrow_dataset(self):
            return _Dataset()

    monkeypatch.setattr(delta_writer_module, "DeltaTable", _Table)
    batches = list(DeltaWriter().read_batches(
        "remote://table", version=7, columns=("name",), batch_size=2, max_files=1
    ))

    assert batches[0].to_pylist() == [{"name": "value"}]
    assert observed["version"] == 7
    assert observed["columns"] == ["name"]
    assert observed["batch_size"] == 2
    assert observed["batch_readahead"] == 0
    assert observed["fragment_readahead"] == 0
    assert observed["use_threads"] is False
    assert observed["cache_metadata"] is False
    assert observed["fragment_scan_options"].pre_buffer is False
    assert observed["fragment_scan_options"].use_buffered_stream is True
