"""Bounded identity capture for dispatched Azure Resource Graph queries."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from .arg_partitioning import HASH_PARTITION_COUNTS

ARG_QUERY_EXECUTION_VERSION = "arg-rest-request/v1"
ARG_ENDPOINT = "https://management.azure.com/providers/Microsoft.ResourceGraph/resources"
ARG_API_VERSION = "2022-10-01"
MAX_ARG_QUERY_REQUESTS = 2 + sum(HASH_PARTITION_COUNTS)
_MAX_REQUEST_BYTES = 64 * 1024


def query_digest(query: str) -> str:
    """Digest the exact UTF-8 query text without normalization."""
    return hashlib.sha256(query.encode("utf-8")).hexdigest()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _same_options(actual: object, expected: Mapping[str, Any]) -> bool:
    return (
        isinstance(actual, dict)
        and actual.keys() == expected.keys()
        and all(
            type(actual[key]) is type(value) and actual[key] == value
            for key, value in expected.items()
        )
    )


def sent_query_digest(
    response: httpx.Response,
    *,
    endpoint: str,
    api_version: str,
    scope_ids: Sequence[str],
    options: Mapping[str, Any],
) -> str | None:
    """Capture the query in the actual HTTP request associated with a response."""
    try:
        request = response.request
        if (
            endpoint != ARG_ENDPOINT
            or api_version != ARG_API_VERSION
            or not 200 <= response.status_code < 300
            or request.method != "POST"
            or request.url != httpx.URL(endpoint, params={"api-version": api_version})
            or request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            != "application/json"
        ):
            return None
        raw = request.content
        if len(raw) > _MAX_REQUEST_BYTES:
            return None
        body = json.loads(raw, object_pairs_hook=_unique_object)
        if (
            not isinstance(body, dict)
            or set(body) != {"subscriptions", "query", "options"}
            or body["subscriptions"] != list(scope_ids)
            or not _same_options(body["options"], options)
            or not isinstance(body["query"], str)
            or not body["query"]
        ):
            return None
        return query_digest(body["query"])
    except (
        AttributeError,
        httpx.RequestNotRead,
        RecursionError,
        RuntimeError,
        TypeError,
        ValueError,
    ):
        return None
