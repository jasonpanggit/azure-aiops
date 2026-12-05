"""Atomic publication of complete OneLake document bodies."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from storage.document_errors import DocumentConflictError, is_missing_onelake_path

try:  # pragma: no cover - azure-core is always installed alongside adlfs
    from azure.core import MatchConditions
    from azure.core.exceptions import (
        HttpResponseError,
        ResourceExistsError,
        ResourceModifiedError,
        ResourceNotFoundError,
    )
except ImportError:  # pragma: no cover - local-disk-only environments
    MatchConditions = None  # type: ignore[assignment,misc]
    HttpResponseError = ()  # type: ignore[assignment]
    ResourceExistsError = ()  # type: ignore[assignment]
    ResourceModifiedError = ()  # type: ignore[assignment]
    ResourceNotFoundError = ()  # type: ignore[assignment]


def _create_remote_bytes(file_client: Any, body: bytes, *, name: str) -> str:
    """Create and verify a uniquely named staging file."""
    try:
        file_client.create_file(if_none_match="*")
    except (ResourceExistsError, ResourceModifiedError) as exc:
        raise DocumentConflictError(f"Document {name} already exists") from exc
    file_client.append_data(body, offset=0, length=len(body))
    flushed = file_client.flush_data(len(body))
    etag = str((flushed or {}).get("etag") or "")
    if not etag:
        try:
            etag = str(file_client.get_file_properties().etag or "")
            if not etag:
                raise RuntimeError(f"Document {name} staging file has no ETag")
            downloaded = file_client.download_file(
                etag=etag, match_condition=MatchConditions.IfNotModified
            ).readall()
        except ResourceNotFoundError as exc:
            if not is_missing_onelake_path(exc):
                raise
            raise DocumentConflictError(
                f"Document {name} staging file disappeared; reload and retry"
            ) from exc
        except ResourceModifiedError as exc:
            raise DocumentConflictError(
                f"Document {name} staging file changed; retained without publication"
            ) from exc
        if downloaded != body:
            raise DocumentConflictError(
                f"Document {name} staging file changed; retained without publication"
            )
    return etag


def _publish_remote_bytes_atomic(
    client: Any, path: str, body: bytes, *, expected_etag: str | None, name: str,
    before_commit: Callable[[], None] | None = None,
    destination_lease_id: str | None = None,
) -> str:
    """Publish a complete sibling with source and destination conditions."""
    parent, _, basename = path.rpartition("/")
    prefix = f"{parent}/" if parent else ""
    temporary_path = f"{prefix}.{basename}.{uuid.uuid4().hex}.tmp"
    temporary = client.get_file_client(temporary_path)
    temporary_etag = _create_remote_bytes(temporary, body, name=name)
    committed_etags: list[str] = []
    rejected_headers: list[str] = []

    def capture(response: Any) -> None:
        if response.http_response.status_code in (200, 201):
            headers = response.http_response.headers
            etag = headers.get("etag")
            if etag:
                committed_etags.append(str(etag))
            rejected = headers.get("x-ms-rejected-headers")
            if rejected:
                rejected_headers.extend(
                    header.strip().casefold() for header in str(rejected).split(",")
                )

    committed = False
    try:
        destination_condition = (
            {"etag": expected_etag, "match_condition": MatchConditions.IfNotModified}
            if expected_etag is not None
            else {"match_condition": MatchConditions.IfMissing}
        )
        if before_commit is not None:
            before_commit()
        temporary.rename_file(
            f"{client.file_system_name}/{path}",
            **destination_condition,
            **({"lease": destination_lease_id} if destination_lease_id is not None else {}),
            source_etag=temporary_etag,
            source_match_condition=MatchConditions.IfNotModified,
            raw_response_hook=capture,
        )
        committed = True
        required_headers = {
            "x-ms-source-if-match",
            "if-match" if expected_etag is not None else "if-none-match",
        }
        if destination_lease_id is not None:
            required_headers.add("x-ms-lease-id")
        if required_headers.intersection(rejected_headers):
            raise RuntimeError(
                f"Document {name} rename rejected a required condition; "
                "the destination may have changed and must be reconciled"
            )
        if not committed_etags:
            raise RuntimeError(f"Document {name} rename returned no commit ETag")
        return committed_etags[-1]
    except ResourceNotFoundError as exc:
        if not is_missing_onelake_path(exc):
            raise
        raise DocumentConflictError(
            f"Document {name} changed during atomic publication; reload and retry"
        ) from exc
    except HttpResponseError as exc:
        if isinstance(exc, (ResourceExistsError, ResourceModifiedError)) or exc.status_code == 412:
            raise DocumentConflictError(
                f"Document {name} changed during atomic publication; reload and retry"
            ) from exc
        raise
    finally:
        if not committed:
            try:
                temporary.delete_file(
                    etag=temporary_etag,
                    match_condition=MatchConditions.IfNotModified,
                )
            except ResourceNotFoundError as exc:
                if not is_missing_onelake_path(exc):
                    raise
            except ResourceModifiedError as exc:
                raise DocumentConflictError(
                    f"Document {name} staging file changed; retained without deletion"
                ) from exc


def _create_remote_bytes_atomic(
    client: Any, path: str, body: bytes, *, name: str,
    before_commit: Callable[[], None] | None = None,
) -> str:
    """Publish a complete sibling only if the destination does not exist."""
    return _publish_remote_bytes_atomic(
        client, path, body, expected_etag=None, name=name, before_commit=before_commit
    )


def _replace_remote_bytes_atomic(
    client: Any, path: str, body: bytes, *, expected_etag: str, name: str,
    before_commit: Callable[[], None] | None = None,
    destination_lease_id: str | None = None,
) -> str:
    """Replace a document only if its observed ETag still matches."""
    return _publish_remote_bytes_atomic(
        client, path, body, expected_etag=expected_etag, name=name,
        before_commit=before_commit, destination_lease_id=destination_lease_id,
    )
