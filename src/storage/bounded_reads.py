"""Guarded byte reads for remote source artifacts."""

from __future__ import annotations

import sys
from typing import Any

from .fs import is_missing_onelake_path


class BoundedReadLimitError(ValueError):
    """A read exceeds its explicitly configured byte budget."""


class BoundedReadConflictError(RuntimeError):
    """A bounded read lacks stable metadata or the source changed."""


class BoundedReadUnsupportedError(RuntimeError):
    """The configured filesystem cannot enforce bounded reads."""


def read_bounded_remote_bytes(
    file_client: Any, *, max_bytes: int
) -> tuple[bytes, str]:
    """Download at most the allowed bytes, pinned to observed OneLake metadata."""
    if type(max_bytes) is not int or not 0 <= max_bytes < sys.maxsize:
        raise ValueError("Read byte limit must be a nonnegative integer")

    from azure.core import MatchConditions
    from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError

    properties = file_client.get_file_properties()
    etag = getattr(properties, "etag", None)
    size = getattr(properties, "size", None)
    if (
        not isinstance(etag, str)
        or not etag.strip()
        or etag.strip() == "*"
        or type(size) is not int
        or size < 0
    ):
        raise BoundedReadConflictError("Bounded read metadata is unavailable")
    if size > max_bytes:
        raise BoundedReadLimitError("Source exceeds byte limit")
    if size == 0:
        # A range request on an empty file can return 416; verify its type and
        # unchanged ETag with a conditional properties request instead.
        resource_type = None

        def capture_type(response: Any) -> None:
            nonlocal resource_type
            resource_type = response.http_response.headers.get("x-ms-resource-type")

        try:
            confirmed = file_client.get_file_properties(
                etag=etag,
                match_condition=MatchConditions.IfNotModified,
                raw_response_hook=capture_type,
            )
        except ResourceModifiedError as exc:
            raise BoundedReadConflictError("Source changed during bounded read") from exc
        except ResourceNotFoundError as exc:
            if not is_missing_onelake_path(exc):
                raise
            raise BoundedReadConflictError("Source disappeared during bounded read") from exc
        if (
            not isinstance(resource_type, str)
            or resource_type.casefold() != "file"
            or getattr(confirmed, "etag", None) != etag
            or type(getattr(confirmed, "size", None)) is not int
            or confirmed.size != 0
        ):
            raise BoundedReadConflictError("Empty source metadata is unavailable or changed")
        return b"", etag
    try:
        body = file_client.download_file(
            offset=0,
            length=max_bytes + 1,
            etag=etag,
            match_condition=MatchConditions.IfNotModified,
            decompress=False,
        ).readall()
    except ResourceModifiedError as exc:
        raise BoundedReadConflictError("Source changed during bounded read") from exc
    except ResourceNotFoundError as exc:
        if not is_missing_onelake_path(exc):
            raise
        raise BoundedReadConflictError("Source disappeared during bounded read") from exc
    if not isinstance(body, bytes):
        raise BoundedReadConflictError("Bounded read returned invalid content")
    if len(body) > max_bytes:
        raise BoundedReadLimitError("Source exceeds byte limit")
    if len(body) != size:
        raise BoundedReadConflictError("Source size changed during bounded read")
    return body, etag
