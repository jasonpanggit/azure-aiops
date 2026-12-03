from __future__ import annotations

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


def _decoded_continuation_token(token: str) -> str:
    try:
        cursor = unquote(token, errors="strict")
    except UnicodeDecodeError:
        raise ValueError("Fabric pagination continuation token must be valid UTF-8") from None
    if not cursor.strip():
        raise ValueError("Fabric pagination continuation has an empty token")
    return cursor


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
        retry_transient: bool = True,
        require_lro_result: bool = False,
        telemetry_skill: str | None = None,
    ) -> dict[str, Any]:
        """Send a request with optional retry and long-running result requirements."""
        url = self._trusted_url(path)
        response = self._send(
            method,
            url,
            params=params,
            json_body=json_body,
            request_id=str(uuid.uuid4()),
            max_attempts=self.max_attempts if retry_transient else 1,
            telemetry_skill=telemetry_skill,
        )
        if response.status_code == 202 and wait_for_completion:
            location = response.headers.get("Location")
            operation_id = response.headers.get("x-ms-operation-id")
            definition_result = (
                not require_lro_result
                and httpx.URL(url).path.rstrip("/").endswith("/getDefinition")
            )
            if operation_id and (definition_result or (not location and require_lro_result)):
                location = self._operation_path(operation_id)
            if not location:
                raise RuntimeError("Fabric returned 202 without an operation Location header")
            return self._wait_for_operation(
                location,
                response.headers.get("Retry-After"),
                operation_id=operation_id,
                require_result=require_lro_result,
                definition_result=definition_result,
            )
        return self._json(response)

    def iter_items(
        self,
        path: str,
        *,
        params: Mapping[str, object] | None = None,
        require_same_collection: bool = False,
        require_value_array: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """Iterate pages with optional collection, filter, and response-shape checks."""
        base_path = path
        collection_url = httpx.URL(self._trusted_url(base_path))
        initial_query = dict(params or {})
        query: Mapping[str, object] | None = initial_query
        next_path = path
        seen_continuations: set[tuple[str, str]] = set()
        while True:
            page = self.request("GET", next_path, params=query)
            # Most Fabric list endpoints paginate under "value", but some
            # (e.g. GET .../lakehouses/{id}/tables) use "data" instead. Accept
            # either, but do not treat an invalid page as an empty result.
            items = (
                page.get("value")
                if require_value_array or "value" in page
                else page.get("data")
            )
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise TypeError("Fabric list response must contain an array of objects")
            token = page.get("continuationToken")
            continuation_uri = page.get("continuationUri")
            if (token is not None and not isinstance(token, str)) or (
                continuation_uri is not None and not isinstance(continuation_uri, str)
            ):
                raise TypeError("Fabric list response has an invalid continuation")
            if require_same_collection and (
                (token is not None and not token.strip())
                or (continuation_uri is not None and not continuation_uri.strip())
            ):
                raise ValueError("Fabric pagination continuation is empty")
            if continuation_uri:
                # continuationUri is a fully-formed absolute URL that already
                # embeds its own continuationToken query string. Pass
                # params=None (not {}) -- httpx replaces the URL's existing
                # query string with whatever `params` is given, even an empty
                # dict, which would strip the embedded token and re-fetch the
                # same page forever.
                next_path = self._trusted_url(continuation_uri)
                if require_same_collection:
                    continuation_url = httpx.URL(next_path)
                    if self._url_origin(continuation_url) != self._url_origin(collection_url):
                        raise ValueError("Fabric pagination continuation changed origin")
                    if continuation_url.path != collection_url.path:
                        raise ValueError("Fabric pagination continuation changed collection")
                    initial_params = httpx.QueryParams(initial_query)
                    try:
                        continuation_params = parse_qsl(
                            continuation_url.query.decode("ascii"),
                            keep_blank_values=True,
                            errors="strict",
                        )
                    except UnicodeDecodeError:
                        raise ValueError(
                            "Fabric pagination continuation must be valid UTF-8"
                        ) from None
                    seen_parameters: set[str] = set()
                    cursor = ""
                    for name, value in continuation_params:
                        if name in seen_parameters:
                            raise ValueError("Fabric pagination continuation has ambiguous parameters")
                        seen_parameters.add(name)
                        if name == "continuationToken":
                            if not value.strip():
                                raise ValueError("Fabric pagination continuation has an empty token")
                            cursor = value
                        elif initial_params.get_list(name) != [value]:
                            raise ValueError("Fabric pagination continuation changed filters")
                    if "continuationToken" not in seen_parameters:
                        raise ValueError("Fabric pagination continuation has no token")
                    if token is not None and _decoded_continuation_token(token) != cursor:
                        raise ValueError("Fabric pagination continuation token does not match URI")
                query = None
                continuation = ("cursor", cursor) if require_same_collection else ("uri", next_path)
            elif token:
                # Always paginate from the original path when following a
                # bare continuationToken. Reusing a previous continuationUri
                # as next_path here would append a second, conflicting
                # continuationToken query param and cause the server to
                # repeat/loop pages.
                next_path = base_path
                # Fabric's token can already be URL-encoded; httpx encodes
                # query parameters when building the request.
                cursor = _decoded_continuation_token(token) if require_same_collection else token
                query = {
                    **(initial_query if require_same_collection else {}),
                    "continuationToken": cursor,
                }
                continuation = ("cursor", cursor) if require_same_collection else ("token", token)
            else:
                continuation = None
            if continuation is not None:
                if continuation in seen_continuations:
                    raise RuntimeError("Fabric pagination continuation repeated")
                seen_continuations.add(continuation)
            yield from items
            if continuation is None:
                return

    def _send(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        json_body: object | None = None,
        request_id: str | None = None,
        max_attempts: int | None = None,
        telemetry_skill: str | None = None,
    ) -> httpx.Response:
        url = self._trusted_url(url)
        last_response: httpx.Response | None = None
        stable_request_id = request_id or str(uuid.uuid4())
        attempts = self.max_attempts if max_attempts is None else max_attempts
        for attempt in range(1, attempts + 1):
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
                if attempt == attempts:
                    raise
                self.sleep(min(2 ** (attempt - 1), 30))
                continue
            last_response = response
            if response.status_code not in self.TRANSIENT_STATUS or attempt == attempts:
                response.raise_for_status()
                return response
            delay = _retry_delay(response.headers.get("Retry-After"), attempt)
            self.sleep(max(0, delay))
        if last_response is None:
            raise RuntimeError("Fabric request retry loop made no attempts")
        last_response.raise_for_status()
        return last_response

    def _wait_for_operation(
        self,
        location: str,
        retry_after: str | None,
        *,
        operation_id: str | None = None,
        require_result: bool = False,
        definition_result: bool = False,
    ) -> dict[str, Any]:
        location = self._trusted_url(location)
        delay = float(retry_after) if retry_after else 1.0
        for _ in range(120):
            self.sleep(max(0, delay))
            response = self._send("GET", location)
            payload = self._json(response)
            status = str(payload.get("status") or "").lower()
            if status in {"succeeded", "completed"}:
                if definition_result:
                    return self.request("GET", f"{location.rstrip('/')}/result")
                resource_location = response.headers.get("Location") or payload.get("resourceLocation")
                if resource_location:
                    return self.request("GET", str(resource_location))
                if require_result:
                    if not operation_id:
                        raise RuntimeError("Fabric operation succeeded without a result location or ID")
                    return self.request("GET", f"{self._operation_path(operation_id)}/result")
                if payload.get("blobInfoId"):
                    return self.request("GET", f"{location.rstrip('/')}/result")
                return payload
            if status in {"failed", "cancelled"}:
                raise RuntimeError(f"Fabric operation failed: {payload}")
            delay = float(response.headers.get("Retry-After") or delay)
        raise TimeoutError(f"Fabric operation did not complete: {location}")

    @staticmethod
    def _operation_path(operation_id: str) -> str:
        return f"/operations/{canonical_fabric_id(operation_id, 'Fabric operation ID')}"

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
