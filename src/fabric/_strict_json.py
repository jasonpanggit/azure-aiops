"""Strict JSON decoding for Fabric authentication and MCP responses."""

from __future__ import annotations

import json


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON member")
        result[key] = value
    return result


def _reject_constant(_value: str) -> object:
    raise ValueError("Invalid JSON constant")


def loads_strict_json(value: str) -> object:
    """Decode JSON while rejecting duplicate members and non-JSON constants."""
    return json.loads(
        value,
        object_pairs_hook=_unique_pairs,
        parse_constant=_reject_constant,
    )
