"""Opt-in proof of the ARG resources request queries for a bound generation."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from onboarding.arg_partitioning import hash_partition_predicate
from onboarding.arg_query_execution import (
    ARG_QUERY_EXECUTION_VERSION,
    MAX_ARG_QUERY_REQUESTS,
    query_digest,
)
from onboarding.query_catalog import QueryCatalog

from .source_binding import _verify_fresh_bound_source_with_manifest

_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, repr=False)
class VerifiedBoundResourceQuery:
    """Verified request-query identity, not a resource membership decision."""

    catalog_query_digest: str
    request_count: int
    _binding_json: bytes = field(repr=False)

    def binding(self) -> dict[str, str]:
        """Return a fresh copy of the exact verified source binding."""
        return json.loads(self._binding_json)


def verify_bound_resource_query(
    value: object,
    *,
    connection_id: str,
    logical_source_generation: str,
    source_root: str | Path,
    now: datetime,
    max_age_seconds: float,
    max_generation_bytes: int,
) -> VerifiedBoundResourceQuery:
    """Verify captured ARG request queries against the catalog and source binding.

    The producer, HTTP transport, provider, and binding authority are trusted.
    This proves neither provider-side attestation nor resource membership.
    """
    if type(max_generation_bytes) is not int or not 0 < max_generation_bytes < sys.maxsize:
        raise ValueError("ingestion_source_byte_limit_invalid")
    fresh, manifest = _verify_fresh_bound_source_with_manifest(
        value,
        connection_id=connection_id,
        logical_source_generation=logical_source_generation,
        source_root=source_root,
        now=now,
        max_age_seconds=max_age_seconds,
        max_generation_bytes=max_generation_bytes,
        require_bounded_reader=True,
    )
    binding = fresh.binding()
    query = next(
        item
        for item in manifest["ontologyInventory"]["queries"]
        if item["query_name"] == "resources"
    )
    receipt = query.get("query_execution")
    if not isinstance(receipt, Mapping) or set(receipt) != {
        "version", "generation_id", "query_digests"
    }:
        raise ValueError("ingestion_resource_query_execution_unproved")
    digests = receipt["query_digests"]
    if (
        receipt["version"] != ARG_QUERY_EXECUTION_VERSION
        or not isinstance(digests, list)
        or not 1 <= len(digests) <= MAX_ARG_QUERY_REQUESTS
        or any(not isinstance(item, str) or not _DIGEST.fullmatch(item) for item in digests)
    ):
        raise ValueError("ingestion_resource_query_execution_unproved")
    if receipt["generation_id"] != binding["ingestion_generation"]:
        raise ValueError("ingestion_resource_query_execution_conflict")

    catalog_specs = [spec for spec in QueryCatalog().build(None) if spec.name == "resources"]
    if len(catalog_specs) != 1:
        raise ValueError("ingestion_resource_query_catalog_invalid")
    spec = catalog_specs[0]
    base = query_digest(spec.query)
    if not _matches_requests(digests, query["paging"], spec.query, base):
        raise ValueError("ingestion_resource_query_execution_conflict")
    return VerifiedBoundResourceQuery(
        catalog_query_digest=base,
        request_count=len(digests),
        _binding_json=json.dumps(binding, sort_keys=True, separators=(",", ":")).encode(),
    )


def _matches_requests(
    digests: list[str], paging: Mapping[str, Any], query: str, base: str
) -> bool:
    if paging["pages_fetched"] == 1:
        return digests == [base]
    partitioning = paging.get("hash_partitioning")
    if not isinstance(partitioning, Mapping):
        return False
    count = len(partitioning["row_counts"])

    def partitions(size: int) -> list[str]:
        return [
            query_digest(f"{query} | where {hash_partition_predicate(index, size)}")
            for index in range(size)
        ]

    if count == 4:
        return digests == [base, *partitions(4), base]
    if count == 16:
        four = partitions(4)
        sixteen = partitions(16)
        return any(
            digests == [base, *four[:prefix], *sixteen, base]
            for prefix in range(1, len(four) + 1)
        )
    return False
