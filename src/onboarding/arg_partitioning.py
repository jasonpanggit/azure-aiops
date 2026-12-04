"""Stable, bounded Resource Graph partitions for replacement inventory."""

from __future__ import annotations

import hashlib

HASH_PARTITION_ALGORITHM = "sha256-lower-id-v1"
HASH_PARTITION_COUNTS = (4, 16)
_HEX_DIGITS = "0123456789abcdef"


def hash_partition_index(resource_id: object, partition_count: int) -> int:
    """Return the partition for a nonempty resource ID."""
    if partition_count not in HASH_PARTITION_COUNTS:
        raise ValueError("Unsupported ARG hash partition count")
    if not isinstance(resource_id, str) or not resource_id.strip():
        raise ValueError("ARG hash partition requires a resource ID")
    prefix = hashlib.sha256(resource_id.lower().encode("utf-8")).hexdigest()[0]
    return int(prefix, 16) // (16 // partition_count)


def hash_partition_predicate(index: int, partition_count: int) -> str:
    """Build the fixed KQL predicate for one exhaustive hash partition."""
    if partition_count not in HASH_PARTITION_COUNTS or not 0 <= index < partition_count:
        raise ValueError("Invalid ARG hash partition")
    width = 16 // partition_count
    values = ", ".join(f"'{digit}'" for digit in _HEX_DIGITS[index * width:(index + 1) * width])
    return f"substring(hash_sha256(tolower(id)), 0, 1) in ({values})"
