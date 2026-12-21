from __future__ import annotations

import re
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar, Protocol
from urllib.parse import parse_qsl, unquote

import httpx


def canonical_fabric_id(value: object, label: str) -> str:
    """Return a canonical nonzero Fabric UUID or raise a validation error."""
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a nonzero UUID")
    try:
        identifier = uuid.UUID(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a nonzero UUID") from exc
    if not identifier.int:
        raise ValueError(f"{label} must be a nonzero UUID")
    return str(identifier)


class TokenCredential(Protocol):
    def get_token(self, *scopes: str): ...


class FabricClient:
    SCOPE = "https://api.fabric.microsoft.com/.default"
    TRANSIENT_STATUS: ClassVar[frozenset[int]] = frozenset({429, 500, 502, 503, 504})
    #: Long-running Fabric item operations (e.g. creating an Ontology item)
    #: return a 202 Location on a regional Power BI/Fabric backend cluster
    #: (e.g. "wabi-west-us3-a-primary-redirect.analysis.windows.net"), not on
    #: api.fabric.microsoft.com itself. Trust that suffix in addition to the
    #: configured API origin so polling those URLs isn't rejected.
    TRUSTED_HOST_SUFFIXES: ClassVar[tuple[str, ...]] = (".analysis.windows.net",)

    def __init__(
        self,
        credential: TokenCredential,
        *,
        base_url: str = "https://api.fabric.microsoft.com/v1",
        http_client: httpx.Client | None = None,
        max_attempts: int = 5,
        timeout_seconds: float = 60,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        self.credential = credential
        self.base_url = base_url.rstrip("/")
        self._base = httpx.URL(self.base_url)
        if self._base.scheme != "https" or not self._base.host:
            raise ValueError("Fabric base_url must use a trusted HTTPS Fabric origin")
        self._origin = self._url_origin(self._base)
        self.http = http_client or httpx.Client(timeout=timeout_seconds)
        self.max_attempts = max_attempts
        self.sleep = sleep

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, object] | None = None,
        json_body: object | None = None,
        wait_for_completion: bool = True,
        telemetry_skill: str | None = None,
    ) -> dict[str, Any]:
        """Send a Fabric request, optionally attributing its initial HTTP retries."""
        url = self._trusted_url(path)
        response = self._send(
            method,
            url,
            params=params,
            json_body=json_body,
            request_id=str(uuid.uuid4()),
            telemetry_skill=telemetry_skill,
        )
        if response.status_code == 202 and wait_for_completion:
            operation_id = response.headers.get("x-ms-operation-id")
            location = (
                f"/operations/{uuid.UUID(operation_id)}"
                if operation_id
                else response.headers.get("Location")
            )
            if not location:
                raise RuntimeError("Fabric returned 202 without an operation Location header")
            return self._wait_for_operation(
                location,
                response.headers.get("Retry-After"),
                fetch_result=httpx.URL(url).path.rstrip("/").endswith("/getDefinition"),
            )
        return self._json(response)

    def iter_items(
        self,
        path: str,
        *,
        params: Mapping[str, object] | None = None,
        strict_items_response: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """Iterate pages, optionally validating the Core List Items response shape."""
        if strict_items_response:
            yield from self._iter_strict_items(path, params=params)
            return
        base_path = path
        query: Mapping[str, object] | None = dict(params or {})
        next_path = path
        while True:
            page = self.request("GET", next_path, params=query)
            # Most Fabric list endpoints paginate under "value", but some
            # (e.g. GET .../lakehouses/{id}/tables) use "data" instead. Accept
            # either so pagination doesn't silently yield zero items.
            items = page.get("value")
            if items is None:
                items = page.get("data")
            for item in items or []:
                if isinstance(item, dict):
                    yield item
            token = page.get("continuationToken")
            continuation_uri = page.get("continuationUri")
            if continuation_uri:
                # continuationUri is a fully-formed absolute URL that already
                # embeds its own continuationToken query string. Pass
                # params=None (not {}) -- httpx replaces the URL's existing
                # query string with whatever `params` is given, even an empty
                # dict, which would strip the embedded token and re-fetch the
                # same page forever.
                next_path = str(continuation_uri)
                query = None
            elif token:
                # Always paginate from the original path when following a
                # bare continuationToken. Reusing a previous continuationUri
                # as next_path here would append a second, conflicting
                # continuationToken query param and cause the server to
                # repeat/loop pages.
                next_path = base_path
                query = {"continuationToken": token}
            else:
                return

    def _iter_strict_items(
        self, path: str, *, params: Mapping[str, object] | None = None
    ) -> Iterator[dict[str, Any]]:
        initial_query = dict(params or {})
        base_url = httpx.URL(self._trusted_url(path))
        next_path = path
        query: Mapping[str, object] | None = initial_query
        while True:
            page = self.request("GET", next_path, params=query)
            if not isinstance(page, dict):
                raise TypeError("Fabric item list response must be an object")
            items = page.get("value")
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise TypeError("Fabric item list response must contain an array of objects")
            token = page.get("continuationToken")
            uri = page.get("continuationUri")
            if any(value is not None and not isinstance(value, str) for value in (token, uri)):
                raise TypeError("Fabric item list response has an invalid continuation")
            if token == "" and uri:
                raise ValueError("Fabric pagination continuation conflicts with empty token")
            cursor = _decode_continuation_token(token) if token else None
            if uri:
                try:
                    url = httpx.URL(uri)
                    same_collection = (
                        url.is_absolute_url
                        and not url.username
                        and not url.password
                        and not url.fragment
                        and self._url_origin(url) == self._url_origin(base_url)
                        and url.raw_path.split(b"?", 1)[0] == base_url.raw_path.split(b"?", 1)[0]
                    )
                except (ValueError, httpx.InvalidURL):
                    same_collection = False
                if not same_collection:
                    raise ValueError("Fabric pagination continuation changed collection or origin")
                try:
                    raw_query = url.query.decode("ascii")
                    _validate_percent_encoding(raw_query)
                    uri_params = parse_qsl(raw_query, keep_blank_values=True, errors="strict")
                except (UnicodeDecodeError, ValueError):
                    raise ValueError("Fabric pagination continuation has an invalid query") from None
                values: dict[str, str] = {}
                for name, value in uri_params:
                    if name in values or (
                        name != "continuationToken" and initial_query.get(name) != value
                    ):
                        raise ValueError("Fabric pagination continuation changed filters")
                    values[name] = value
                uri_cursor = values.get("continuationToken")
                if not uri_cursor or not uri_cursor.strip():
                    raise ValueError("Fabric pagination continuation has no token")
                if cursor is not None and cursor != uri_cursor:
                    raise ValueError("Fabric pagination continuation token does not match URI")
                cursor = uri_cursor
            if cursor is not None:
                next_path = path
                query = {**initial_query, "continuationToken": cursor}
            yield from items
            if cursor is None:
                return

    def _send(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        json_body: object | None = None,
        request_id: str | None = None,
        telemetry_skill: str | None = None,
    ) -> httpx.Response:
        url = self._trusted_url(url)
        last_response: httpx.Response | None = None
        stable_request_id = request_id or str(uuid.uuid4())
        for attempt in range(1, self.max_attempts + 1):
            token = self.credential.get_token(self.SCOPE).token
            try:
                response = self.http.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    follow_redirects=False,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                        "x-ms-client-request-id": stable_request_id,
                        **({"x-ms-fabric-skill": telemetry_skill} if telemetry_skill else {}),
                    },
                )
            except httpx.TransportError:
                if attempt == self.max_attempts:
                    raise
                self.sleep(min(2 ** (attempt - 1), 30))
                continue
            last_response = response
            if response.status_code not in self.TRANSIENT_STATUS or attempt == self.max_attempts:
                response.raise_for_status()
                return response
            delay = _retry_delay(response.headers.get("Retry-After"), attempt)
            self.sleep(max(0, delay))
        if last_response is None:
            raise RuntimeError("Fabric request retry loop made no attempts")
        last_response.raise_for_status()
        return last_response

    def _wait_for_operation(
        self, location: str, retry_after: str | None, *, fetch_result: bool = False
    ) -> dict[str, Any]:
        location = self._trusted_url(location)
        delay = float(retry_after) if retry_after else 1.0
        for _ in range(120):
            self.sleep(max(0, delay))
            response = self._send("GET", location)
            payload = self._json(response)
            status = str(payload.get("status") or "").lower()
            if status in {"succeeded", "completed"}:
                if fetch_result:
                    return self.request("GET", f"{location.rstrip('/')}/result")
                resource_location = response.headers.get("Location") or payload.get("resourceLocation")
                if resource_location:
                    return self.request("GET", str(resource_location))
                if payload.get("blobInfoId"):
                    return self.request("GET", f"{location.rstrip('/')}/result")
                return payload
            if status in {"failed", "cancelled"}:
                raise RuntimeError(f"Fabric operation failed: {payload}")
            delay = float(response.headers.get("Retry-After") or delay)
        raise TimeoutError(f"Fabric operation did not complete: {location}")

    def _trusted_url(self, value: str) -> str:
        candidate = httpx.URL(value)
        if not candidate.is_absolute_url:
            candidate = httpx.URL(f"{self.base_url}/{value.lstrip('/')}")
        host = str(candidate.host or "").casefold()
        is_trusted_origin = self._url_origin(candidate) == self._origin
        is_trusted_suffix = host.endswith(self.TRUSTED_HOST_SUFFIXES)
        if (
            candidate.scheme != "https"
            or not (is_trusted_origin or is_trusted_suffix)
            or candidate.username
            or candidate.password
        ):
            raise ValueError("Fabric URL must use the trusted HTTPS Fabric origin")
        return str(candidate)

    @staticmethod
    def _url_origin(url: httpx.URL) -> tuple[str, str, int]:
        port = url.port or (443 if url.scheme == "https" else 80)
        return url.scheme.casefold(), str(url.host or "").casefold(), port

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        if response.status_code == 204 or not response.content:
            return {}
        payload = response.json()
        if not isinstance(payload, dict):
            raise TypeError("Fabric API returned a non-object JSON response")
        return payload


def _decode_continuation_token(token: str) -> str:
    _validate_percent_encoding(token)
    try:
        cursor = unquote(token, errors="strict")
    except UnicodeDecodeError:
        raise ValueError("Fabric pagination continuation token must be valid UTF-8") from None
    if not cursor.strip():
        raise ValueError("Fabric pagination continuation has an empty token")
    return cursor


def _validate_percent_encoding(value: str) -> None:
    if re.search(r"%(?![0-9A-Fa-f]{2})", value):
        raise ValueError("Fabric pagination continuation has invalid percent encoding")


def _retry_delay(value: str | None, attempt: int) -> float:
    if not value:
        return float(min(2 ** (attempt - 1), 30))
    try:
        return max(0.0, float(value))
    except ValueError:
        retry_at = parsedate_to_datetime(value)
        now = datetime.now(UTC)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        return max(0.0, (retry_at - now).total_seconds())
