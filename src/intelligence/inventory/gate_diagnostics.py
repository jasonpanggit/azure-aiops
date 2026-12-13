"""Row-data-free diagnostics for a G1 content mismatch.

A mismatching row is identified only by a short digest of its key; each differing
column is described by the *shape* of both values (type, lengths, character-class flags)
and by a coarse relation between them (truncation, whitespace, JSON-equivalent, ...).
Values themselves never leave this module.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pyarrow as pa

SAMPLE_ROWS = 200
DETAILED_ROWS = 10


def key_id(key: Sequence[Any]) -> str:
    """A short, non-reversible id for a row key."""
    return hashlib.sha256(
        json.dumps(list(key), ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()[:12]


def shape(value: Any) -> dict[str, Any]:
    """Classify a value without revealing it."""
    if value is None:
        return {"type": "NoneType"}
    result: dict[str, Any] = {"type": type(value).__name__}
    if isinstance(value, str):
        result.update(
            length=len(value),
            utf8_bytes=len(value.encode("utf-8", "replace")),
            empty=value == "",
            non_ascii=not value.isascii(),
            leading_whitespace=value[:1].isspace(),
            trailing_whitespace=value[-1:].isspace(),
            nbsp="\u00a0" in value,
            replacement_char="\ufffd" in value,
            control_chars=any(ord(char) < 32 and char not in "\t\n\r" for char in value),
        )
    return result


def _json_equal(expected: str, actual: str) -> bool:
    try:
        return json.loads(expected) == json.loads(actual)
    except ValueError:
        return False


def relation(expected: Any, actual: Any) -> str:
    """Name how two differing values relate; one fixed label, never content."""
    if expected is None or actual is None:
        other = actual if expected is None else expected
        return "none_vs_empty" if other == "" else "none_vs_value"
    if type(expected) is not type(actual) or not isinstance(expected, str):
        return "type_or_value_differs"
    if expected.rstrip() == actual.rstrip():
        return "trailing_whitespace"
    if expected.strip() == actual.strip():
        return "surrounding_whitespace"
    if len(actual) < len(expected) and expected.startswith(actual):
        return "actual_is_prefix_truncation"
    if len(actual.encode("utf-8", "replace")) < len(expected.encode("utf-8")) and expected.encode(
        "utf-8"
    ).startswith(actual.encode("utf-8", "replace")):
        return "actual_is_prefix_truncation_bytes"
    if _json_equal(expected, actual):
        return "json_equivalent"
    if unicodedata.normalize("NFC", expected) == unicodedata.normalize("NFC", actual):
        return "unicode_normalization"
    if expected.casefold() == actual.casefold():
        return "case_only"
    if "\ufffd" in actual:
        return "replacement_characters"
    return "same_length_different_content" if len(expected) == len(actual) else "other"


def diagnose(
    table: Any,
    columns: Sequence[pa.Field],
    key_names: Sequence[str],
    sample: Sequence[Mapping[str, Any]],
    normalize: Callable[[pa.Field, Any], Any],
    *,
    unexpected: int,
    missing: int,
) -> dict[str, Any]:
    """Compare sampled SQL rows to the canonical rows with the same key, by column."""
    fields = {field.name: field for field in columns}
    key_fields = [fields[name] for name in key_names]

    def key_of(row: Mapping[str, Any]) -> tuple[Any, ...]:
        return tuple(normalize(field, row.get(field.name)) for field in key_fields)

    wanted = {key_of(row) for row in sample}
    expected_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
    for canonical in table.canonical_rows:
        row = json.loads(canonical)
        key = key_of(row)
        if key in wanted:
            expected_by_key.setdefault(key, row)

    column_counts: Counter[str] = Counter()
    relation_counts: Counter[str] = Counter()
    rows: list[dict[str, Any]] = []
    unmatched = 0
    for actual in sample:
        key = key_of(actual)
        expected = expected_by_key.get(key)
        if expected is None:
            unmatched += 1
            rows.append({"key_id": key_id(key), "expected_row_found": False})
            continue
        differing: dict[str, Any] = {}
        for field in columns:
            want = normalize(field, expected.get(field.name))
            got = normalize(field, actual.get(field.name))
            if want != got:
                label = relation(want, got)
                differing[field.name] = {
                    "expected": shape(want), "actual": shape(got), "relation": label,
                }
                column_counts[field.name] += 1
                relation_counts[f"{field.name}:{label}"] += 1
        rows.append({"key_id": key_id(key), "expected_row_found": True, "columns": differing})
    rows.sort(key=lambda item: item["key_id"])
    return {
        "key_columns": list(key_names),
        "unexpected_rows": unexpected,
        "missing_rows": missing,
        "sampled_rows": len(sample),
        "sampled_rows_without_expected_key": unmatched,
        "mismatching_columns": dict(sorted(column_counts.items())),
        "column_relations": dict(sorted(relation_counts.items())),
        "rows": rows[:DETAILED_ROWS],
    }
