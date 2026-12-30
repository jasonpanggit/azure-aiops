from __future__ import annotations

import json
import logging
import math
import re
import subprocess  # nosec B404
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Protocol
from urllib.parse import parse_qs, quote, urlparse

import httpx
from azure.core.exceptions import AzureError

from intelligence.vulnerability.acquisition import (
    AcquisitionFailureCode,
    ProviderQueryError,
    QueryExecutionReceipt,
)

from .arg_partitioning import (
    HASH_PARTITION_COUNTS,
    hash_partition_index,
    hash_partition_predicate,
)
from .arg_query_execution import (
    ARG_API_VERSION,
    ARG_ENDPOINT,
    MAX_ARG_QUERY_REQUESTS,
    sent_query_digest,
)
from .query_catalog import (
    MONITOR_LINEAGE_NAME,
    MONITOR_LINEAGE_PAGE_SIZE,
    MonitorAlertLineageSpec,
    MonitorLineageSendPermit,
    MonitorLineageSourceBinding,
    is_monitor_lineage_spec,
    monitor_alert_lineage_query,
)
from .query_contract import QuerySpec

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class PagedArgQueryResult:
    """Rows plus non-secret proof that ARG continuation was exhausted."""

    rows: tuple[dict[str, Any], ...]
    pages_fetched: int
    page_size: int
    max_pages: int
    complete: bool
    provider_verified: bool = False
    hash_partition_counts: tuple[int, ...] = ()
    hash_partition_initial_total: int | None = None
    hash_partition_final_total: int | None = None
    query_execution: QueryExecutionReceipt | None = None
    provider_count_conflict: bool = False


class _ArgQueryTrace:
    def __init__(self) -> None:
        self._digests: list[str] | None = []

    def record(self, digest: str | None) -> None:
        if self._digests is None:
            return
        if digest is None or len(self._digests) >= MAX_ARG_QUERY_REQUESTS:
            self._digests = None
        else:
            self._digests.append(digest)

    def receipt(self) -> QueryExecutionReceipt | None:
        if not self._digests:
            return None
        return QueryExecutionReceipt(tuple(self._digests))


class _ArgPage(tuple):
    """Keep the original two-item page interface while carrying request evidence."""

    query_digest: str | None

    def __new__(cls, payload: object, rows: list[dict], digest: str | None):
        result = super().__new__(cls, (payload, rows))
        result.query_digest = digest
        return result


@dataclass(frozen=True)
class CostQueryResult:
    """Cost rows, completed scopes, and any provider-requested retry boundary."""

    rows: tuple[dict[str, Any], ...]
    completed_subscriptions: tuple[str, ...]
    failed_subscriptions: tuple[str, ...]
    verified_subscriptions: tuple[str, ...] = ()
    retry_not_before: datetime | None = None
    retry_delay_invalid: bool = False


class _CostQueryFailure(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        retry_not_before: datetime | None = None,
        retry_delay_invalid: bool = False,
    ) -> None:
        super().__init__(message)
        self.retry_not_before = retry_not_before
        self.retry_delay_invalid = retry_delay_invalid


class CommandRunner(Protocol):
    def run(self, command: list[str], timeout: int) -> CommandResult: ...


class HttpRequester(Protocol):
    def __call__(self, method: str, url: str, **kwargs: Any) -> httpx.Response: ...


class SubprocessRunner:
    def run(self, command: list[str], timeout: int) -> CommandResult:
        # Safe: command is an internal argv list, never shell text.
        completed = subprocess.run(  # nosec B603
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return CommandResult(completed.returncode, completed.stdout, completed.stderr)


class AzureMcpClient:
    """Thin process adapter over the official Azure MCP CLI."""

    def __init__(
        self,
        runner: CommandRunner | None = None,
        command_prefix: tuple[str, ...] = ("azmcp",),
        timeout: int = 60,
    ) -> None:
        self.runner = runner or SubprocessRunner()
        if not command_prefix:
            raise ValueError("Azure MCP command_prefix cannot be empty")
        self.command_prefix = command_prefix
        self.timeout = timeout

    def list_subscriptions(self, tenant_id: str = "") -> list[dict]:
        command = [*self.command_prefix, "subscription", "list"]
        if tenant_id:
            command.extend(["--tenant", tenant_id])
        result = self.runner.run(command, self.timeout)
        if result.returncode:
            raise RuntimeError(f"Azure MCP subscription discovery failed: {result.stderr.strip()}")
        payload = _load_json(result.stdout, "Azure MCP")
        if int(payload.get("status", 500)) >= 400:
            raise RuntimeError(f"Azure MCP subscription discovery failed: {payload.get('message', payload)}")
        rows = payload.get("results") or []
        if isinstance(rows, dict):
            rows = rows.get("subscriptions") or []
        if not isinstance(rows, list):
            raise TypeError("Azure MCP returned an invalid subscription result")
        return rows


def _arg_continuation_token(payload: dict[str, Any], query_name: str) -> str | None:
    token: str | None = None
    for key in ("skip_token", "skipToken", "$skipToken"):
        value = payload.get(key)
        if value is None or value == "":
            continue
        if not isinstance(value, str) or not value.strip():
            raise TypeError(f"ARG query '{query_name}' returned invalid continuation metadata")
        if token is not None and token != value:
            raise TypeError(f"ARG query '{query_name}' returned conflicting continuation metadata")
        token = value

    truncated: bool | None = None
    for key in ("resultTruncated", "result_truncated"):
        if key not in payload:
            continue
        value = payload[key]
        if isinstance(value, bool):
            current = value
        elif isinstance(value, str) and value in ("true", "false"):
            current = value == "true"
        else:
            raise TypeError(f"ARG query '{query_name}' returned invalid truncation metadata")
        if truncated is not None and truncated != current:
            raise TypeError(f"ARG query '{query_name}' returned conflicting truncation metadata")
        truncated = current
    if truncated and token is None:
        raise RuntimeError(
            f"ARG query '{query_name}' paging is truncated without a usable continuation token"
        )
    return token


def _arg_page_total(payload: object, page: list[dict], query_name: str) -> int | None:
    if not isinstance(payload, dict):
        return None
    totals = [payload[key] for key in ("totalRecords", "total_records") if key in payload]
    if "count" not in payload or not totals or not any(
        key in payload for key in ("resultTruncated", "result_truncated")
    ):
        return None
    count = payload["count"]
    if (
        isinstance(count, bool)
        or not isinstance(count, int)
        or count != len(page)
        or any(
            isinstance(total, bool) or not isinstance(total, int) or total < count
            for total in totals
        )
        or len(set(totals)) != 1
    ):
        raise TypeError(f"ARG query '{query_name}' returned invalid count metadata")
    return totals[0]


def _arg_count_conflict(totals: list[int], row_count: int) -> bool:
    return bool(totals) and (len(set(totals)) != 1 or totals[0] != row_count)


def _arg_observed_totals(payload: object) -> list[int]:
    if not isinstance(payload, dict):
        return []
    return [
        value
        for key in ("totalRecords", "total_records")
        if (value := payload.get(key)) is not None
        and not isinstance(value, bool)
        and isinstance(value, int)
        and value >= 0
    ]


class AzureCliArgClient:
    """ARG query fallback because Azure MCP has no arbitrary ARG query tool."""

    def __init__(
        self,
        runner: CommandRunner | None = None,
        page_size: int = 1000,
        max_pages: int = 1000,
        timeout: int = 60,
    ) -> None:
        self.runner = runner or SubprocessRunner()
        if page_size < 1:
            raise ValueError("ARG page_size must be positive")
        if max_pages < 1:
            raise ValueError("ARG max_pages must be positive")
        self.page_size = page_size
        self.max_pages = max_pages
        self.timeout = timeout

    def query(self, spec: QuerySpec, scope_ids: list[str]) -> list[dict]:
        return list(self.query_with_metadata(spec, scope_ids).rows)

    def query_with_metadata(
        self,
        spec: QuerySpec,
        scope_ids: list[str],
    ) -> PagedArgQueryResult:
        rows: list[dict] = []
        continuation_token: str | None = None
        seen_tokens: set[str] = set()
        provider_verified = True
        totals: list[int] = []
        for page_number in range(1, self.max_pages + 1):
            command = [
                "az",
                "graph",
                "query",
                "--graph-query",
                spec.query,
                "--first",
                str(self.page_size),
                "--only-show-errors",
                "--output",
                "json",
            ]
            if scope_ids:
                scope_option = (
                    "--management-groups"
                    if spec.scope == "management_groups"
                    else "--subscriptions"
                )
                command.extend([scope_option, *scope_ids])
            if continuation_token:
                command.extend(["--skip-token", continuation_token])
            result = self.runner.run(command, self.timeout)
            if result.returncode:
                detail = result.stderr.strip() or result.stdout.strip() or "unknown Azure CLI error"
                raise RuntimeError(f"ARG query '{spec.name}' failed: {detail}")
            payload = _load_json(result.stdout, f"ARG query {spec.name}")
            page = payload.get("data") if isinstance(payload, dict) else payload
            if not isinstance(page, list):
                raise TypeError(f"ARG query '{spec.name}' returned an invalid page")
            if any(not isinstance(item, dict) for item in page):
                raise TypeError(f"ARG query '{spec.name}' returned an invalid page row")
            rows.extend(page)
            total = _arg_page_total(payload, page, spec.name)
            totals.extend(_arg_observed_totals(payload))
            if total is None:
                provider_verified = False
            continuation_token = _arg_continuation_token(payload, spec.name)
            if not continuation_token:
                count_conflict = _arg_count_conflict(totals, len(rows))
                return PagedArgQueryResult(
                    rows=tuple(rows),
                    pages_fetched=page_number,
                    page_size=self.page_size,
                    max_pages=self.max_pages,
                    complete=True,
                    provider_verified=provider_verified and not count_conflict,
                    provider_count_conflict=count_conflict,
                )
            if continuation_token in seen_tokens:
                raise RuntimeError(f"ARG query '{spec.name}' paging repeated a continuation token")
            seen_tokens.add(continuation_token)
        raise RuntimeError(f"ARG query '{spec.name}' exceeded max_pages={self.max_pages}")


class DiagnosticSettingsReadError(RuntimeError):
    """A bounded Azure Monitor Diagnostic Settings read failed."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        self.status_code = status_code
        super().__init__(message)


class AzureMonitorDiagnosticSettingsClient:
    """Read one resource's Azure Monitor Diagnostic Settings from ARM."""

    endpoint = "https://management.azure.com"
    api_version = "2021-05-01-preview"
    arm_scope = "https://management.azure.com/.default"

    def __init__(
        self,
        credential: Any,
        *,
        requester: HttpRequester | None = None,
        timeout: float = 20.0,
        max_pages: int = 20,
    ) -> None:
        if max_pages < 1:
            raise ValueError("Diagnostic Settings max_pages must be positive")
        self.credential = credential
        self.requester = requester or httpx.request
        self.timeout = timeout
        self.max_pages = max_pages

    def list_resource_settings(
        self,
        resource_id: str,
        *,
        authorized_subscription_ids: set[str],
    ) -> tuple[dict[str, Any], ...]:
        """List every setting for one authorized resource; reject truncation."""
        path = _diagnostic_settings_path(resource_id, authorized_subscription_ids)
        url = f"{self.endpoint}{path}"
        params: dict[str, str] | None = {"api-version": self.api_version}
        try:
            token = self.credential.get_token(self.arm_scope)
        except AzureError as exc:
            raise DiagnosticSettingsReadError(
                "Could not acquire the authorized ARM token.",
                status_code=401,
            ) from exc
        access_token = str(getattr(token, "token", "") or "")
        if not access_token:
            raise DiagnosticSettingsReadError(
                "Azure credential returned an empty ARM token."
            )
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }
        results: list[dict[str, Any]] = []
        for _page_number in range(1, self.max_pages + 1):
            try:
                response = self.requester(
                    "GET",
                    url,
                    params=params,
                    headers=headers,
                    timeout=self.timeout,
                )
            except httpx.HTTPError as exc:
                raise DiagnosticSettingsReadError(
                    "Azure Monitor Diagnostic Settings request failed."
                ) from exc
            if response.is_error:
                raise DiagnosticSettingsReadError(
                    "Azure Monitor Diagnostic Settings request was rejected.",
                    status_code=response.status_code,
                )
            try:
                payload = response.json()
            except ValueError as exc:
                raise DiagnosticSettingsReadError(
                    "Azure returned malformed Diagnostic Settings JSON."
                ) from exc
            if not isinstance(payload, dict) or not isinstance(
                payload.get("value"), list
            ):
                raise DiagnosticSettingsReadError(
                    "Azure returned an invalid Diagnostic Settings collection."
                )
            page = payload["value"]
            if any(not isinstance(item, dict) for item in page):
                raise DiagnosticSettingsReadError(
                    "Azure returned a malformed Diagnostic Settings item."
                )
            results.extend(page)
            next_link = payload.get("nextLink")
            if next_link is None or next_link == "":
                return tuple(results)
            if not isinstance(next_link, str):
                raise DiagnosticSettingsReadError(
                    "Azure returned invalid Diagnostic Settings pagination metadata."
                )
            url = _validated_diagnostic_next_link(
                next_link,
                expected_path=path,
                endpoint=self.endpoint,
                api_version=self.api_version,
            )
            params = None
        raise DiagnosticSettingsReadError(
            "Diagnostic Settings pagination exceeded the configured page bound."
        )


def _unique_arg_members(items: list[tuple[str, Any]]) -> dict[str, Any]:
    members = dict(items)
    if len(members) != len(items):
        raise ValueError("ARG response contains duplicate members")
    return members


_PRIVATE_MONITOR_REQUEST = ContextVar("private_monitor_request", default=False)
_PRIVATE_MONITOR_LOGGERS = (
    "httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy", "httpcore.socks",
    "azure.core.pipeline.policies.http_logging_policy",
    "azure.core.pipeline.transport._requests_basic",
    "azure.identity._internal.aad_client_base",
    "azure.identity._internal.get_token_mixin",
    "msal.application", "msal.authority", "msal.oauth2cli.oauth2", "msal.token_cache",
    "urllib3.connectionpool", "urllib3.util.retry",
)


def _allow_transport_log(_record: logging.LogRecord) -> bool:
    return not _PRIVATE_MONITOR_REQUEST.get()


@contextmanager
def _private_monitor_transport() -> Iterator[None]:
    # The same client libraries serve ordinary queries. Suppress only the
    # records emitted on this request's synchronous credential/transport path.
    for name in _PRIVATE_MONITOR_LOGGERS:
        logging.getLogger(name).addFilter(_allow_transport_log)
    token = _PRIVATE_MONITOR_REQUEST.set(True)
    try:
        yield
    finally:
        _PRIVATE_MONITOR_REQUEST.reset(token)


class AzureResourceGraphClient:
    """Query scoped ARG pages with at most three retries per page by default."""

    endpoint = ARG_ENDPOINT
    api_version = ARG_API_VERSION

    def __init__(
        self,
        credential: Any,
        *,
        page_size: int = 1000,
        max_pages: int = 1000,
        timeout: int = 60,
        requester: HttpRequester | None = None,
        max_retries: int = 3,
        retry_sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.credential = credential
        if max_retries < 0:
            raise ValueError("ARG max_retries cannot be negative")
        self.max_retries = max_retries
        self.retry_sleep = retry_sleep
        if page_size < 1:
            raise ValueError("ARG page_size must be positive")
        if max_pages < 1:
            raise ValueError("ARG max_pages must be positive")
        self.page_size = page_size
        self.max_pages = max_pages
        self.timeout = timeout
        self.requester = requester or httpx.request
        self._query_identity_requester = self.requester if requester is None else None

    def query(self, spec: QuerySpec, scope_ids: list[str]) -> list[dict]:
        return list(self.query_with_metadata(spec, scope_ids).rows)

    @_private_monitor_transport()
    def query_monitor_lineage_one_page(
        self,
        spec: QuerySpec,
        scope_ids: list[str],
        *,
        permit: MonitorLineageSendPermit,
    ) -> PagedArgQueryResult | AcquisitionFailureCode:
        """One direct REST request; all negative outcomes are rowless and safe."""
        failure = AcquisitionFailureCode
        if type(permit) is not MonitorLineageSendPermit or permit.spec != spec:
            return failure.AUTHORIZATION_FAILED
        binding = permit.binding
        try:
            if (
                type(spec) is not MonitorAlertLineageSpec
                or type(binding) is not MonitorLineageSourceBinding
                or not binding.root.is_absolute()
                or not binding.tenant_id
                or not binding.connection_id
                or scope_ids != [binding.subscription_id]
                or spec != monitor_alert_lineage_query(spec.resource_id, spec.since, spec.until)
                or spec.since.tzinfo is not UTC
                or spec.until.tzinfo is not UTC
                or spec.subscription_id != binding.subscription_id.casefold()
                or self.endpoint != ARG_ENDPOINT
                or self.api_version != ARG_API_VERSION
            ):
                return failure.MALFORMED_RESPONSE
        except (AttributeError, TypeError, ValueError, OverflowError):
            return failure.MALFORMED_RESPONSE

        try:
            permit.assert_available()
            access_token = self._access_token(spec, scope_ids)
        except (TimeoutError, httpx.TimeoutException):
            return failure.PROVIDER_TIMEOUT
        except (AzureError, PermissionError, RuntimeError):
            return failure.AUTHORIZATION_FAILED
        if not isinstance(access_token, str):
            return failure.AUTHORIZATION_FAILED
        headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
        payload = {
            "subscriptions": list(scope_ids), "query": spec.query, "options": {"$top": MONITOR_LINEAGE_PAGE_SIZE},
        }
        try:
            remaining = permit.authorize_send()
        except TimeoutError:
            return failure.PROVIDER_TIMEOUT
        except (PermissionError, RuntimeError):
            return failure.AUTHORIZATION_FAILED
        try:
            response = self.requester(
                "POST",
                self.endpoint,
                params={"api-version": self.api_version},
                headers=headers,
                json=payload,
                timeout=min(self.timeout, remaining),
            )
        except (TimeoutError, httpx.TimeoutException):
            return failure.PROVIDER_TIMEOUT
        except (OSError, httpx.TransportError):
            return failure.PROVIDER_UNAVAILABLE
        try:
            permit.assert_response_current()
        except TimeoutError:
            return failure.PROVIDER_TIMEOUT
        except (PermissionError, RuntimeError):
            return failure.AUTHORIZATION_FAILED
        if response.status_code in {401, 403}:
            return failure.AUTHORIZATION_FAILED
        if response.status_code in {408, 504}:
            return failure.PROVIDER_TIMEOUT
        if response.status_code != 200:
            return failure.PROVIDER_UNAVAILABLE
        try:
            payload = response.json(object_pairs_hook=_unique_arg_members)
            page = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(page, list) or any(not isinstance(row, dict) for row in page):
                return failure.MALFORMED_RESPONSE
            if _arg_continuation_token(payload, MONITOR_LINEAGE_NAME) or any(
                alias in payload for alias in ("skip_token", "skipToken", "$skipToken")
            ):
                return failure.PAGING_INCOMPLETE
            if _arg_page_total(payload, page, MONITOR_LINEAGE_NAME) != len(page):
                return failure.MALFORMED_RESPONSE
        except (TypeError, ValueError):
            return failure.MALFORMED_RESPONSE
        except RuntimeError:
            return failure.PAGING_INCOMPLETE
        if len(page) >= MONITOR_LINEAGE_PAGE_SIZE:
            return failure.PAGING_INCOMPLETE
        try:
            permit.assert_response_current()
        except TimeoutError:
            return failure.PROVIDER_TIMEOUT
        except (PermissionError, RuntimeError):
            return failure.AUTHORIZATION_FAILED
        return PagedArgQueryResult(
            rows=tuple(page), pages_fetched=1, page_size=MONITOR_LINEAGE_PAGE_SIZE,
            max_pages=1, complete=True, provider_verified=True,
        )

    def query_with_metadata(
        self,
        spec: QuerySpec,
        scope_ids: list[str],
    ) -> PagedArgQueryResult:
        if is_monitor_lineage_spec(spec):
            raise ProviderQueryError(AcquisitionFailureCode.MALFORMED_RESPONSE)
        access_token = self._access_token(spec, scope_ids)
        rows: list[dict] = []
        skip_token: str | None = None
        seen_tokens: set[str] = set()
        provider_verified = True
        totals: list[int] = []
        trace = _ArgQueryTrace() if spec.name == "resources" else None
        for page_number in range(1, self.max_pages + 1):
            result = self._query_page(
                spec, scope_ids, access_token, skip_token=skip_token
            )
            payload, page = result
            if trace is not None:
                trace.record(getattr(result, "query_digest", None))
            rows.extend(page)
            total = _arg_page_total(payload, page, spec.name)
            totals.extend(_arg_observed_totals(payload))
            if total is None:
                provider_verified = False
            skip_token = (
                _arg_continuation_token(payload, spec.name)
                if isinstance(payload, dict)
                else None
            )
            if not skip_token:
                count_conflict = _arg_count_conflict(totals, len(rows))
                return PagedArgQueryResult(
                    rows=tuple(rows),
                    pages_fetched=page_number,
                    page_size=self.page_size,
                    max_pages=self.max_pages,
                    complete=True,
                    provider_verified=provider_verified and not count_conflict,
                    query_execution=trace.receipt() if trace is not None else None,
                    provider_count_conflict=count_conflict,
                )
            if skip_token in seen_tokens:
                raise RuntimeError(f"ARG query '{spec.name}' paging repeated a continuation token")
            seen_tokens.add(skip_token)
        raise RuntimeError(f"ARG query '{spec.name}' exceeded max_pages={self.max_pages}")

    def _post_with_retry(self, body: dict[str, Any], access_token: str) -> httpx.Response:
        # Transient transport failures (for example ephemeral-port exhaustion
        # surfacing as ConnectError) and throttling are retried within a
        # bounded budget; any other outcome is returned or raised unchanged.
        for attempt in range(self.max_retries + 1):
            try:
                response = self.requester(
                    "POST",
                    self.endpoint,
                    params={"api-version": self.api_version},
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "application/json",
                    },
                    json=body,
                    timeout=self.timeout,
                )
            except httpx.TransportError as exc:
                if attempt >= self.max_retries:
                    raise
                delay = min(2.0**attempt, 30.0)
                logger.warning(
                    "ARG transport %s; retry %d/%d in %.1fs",
                    type(exc).__name__, attempt + 1, self.max_retries, delay,
                )
                self.retry_sleep(delay)
                continue
            if response.status_code not in {429, 503} or attempt >= self.max_retries:
                return response
            delay = _retry_delay(response, attempt)
            logger.warning(
                "ARG HTTP %d; retry %d/%d in %.1fs",
                response.status_code, attempt + 1, self.max_retries, delay,
            )
            self.retry_sleep(delay)
        raise RuntimeError("ARG request was not attempted")

    def query_partitioned_with_metadata(
        self, spec: QuerySpec, scope_ids: list[str]
    ) -> PagedArgQueryResult:
        """Read a replacement inventory without paginating across changing rows."""
        if is_monitor_lineage_spec(spec):
            raise ProviderQueryError(AcquisitionFailureCode.MALFORMED_RESPONSE)
        access_token = self._access_token(spec, scope_ids)
        trace = _ArgQueryTrace() if spec.name == "resources" else None
        result = self._query_page(spec, scope_ids, access_token)
        payload, page = result
        if trace is not None:
            trace.record(getattr(result, "query_digest", None))
        total = _arg_page_total(payload, page, spec.name)
        continuation = (
            _arg_continuation_token(payload, spec.name)
            if isinstance(payload, dict)
            else None
        )
        if continuation is None:
            count_conflict = _arg_count_conflict(_arg_observed_totals(payload), len(page))
            return PagedArgQueryResult(
                rows=tuple(page),
                pages_fetched=1,
                page_size=self.page_size,
                max_pages=self.max_pages,
                complete=True,
                provider_verified=total is not None and not count_conflict,
                query_execution=trace.receipt() if trace is not None else None,
                provider_count_conflict=count_conflict,
            )
        if total is None or total <= len(page):
            raise RuntimeError(f"ARG query '{spec.name}' partition proof lacks provider metadata")
        if re.search(r"\b(?:ago|now)\s*\(", spec.query, re.IGNORECASE):
            raise RuntimeError(f"ARG query '{spec.name}' has a moving partition window")

        for partition_count in HASH_PARTITION_COUNTS:
            if partition_count > self.max_pages:
                continue
            try:
                rows, counts = self._query_hash_partitions(
                    spec, scope_ids, access_token, partition_count, trace=trace
                )
            except _ArgPartitionOverflow:
                continue
            result = self._query_page(spec, scope_ids, access_token)
            final_payload, final_page = result
            if trace is not None:
                trace.record(getattr(result, "query_digest", None))
            final_total = _arg_page_total(final_payload, final_page, spec.name)
            final_continuation = (
                _arg_continuation_token(final_payload, spec.name)
                if isinstance(final_payload, dict)
                else None
            )
            if (
                final_total is None
                or total != final_total
                or total != len(rows)
                or (final_total > len(final_page)) != (final_continuation is not None)
            ):
                raise RuntimeError(f"ARG query '{spec.name}' partition totals changed")
            return PagedArgQueryResult(
                rows=tuple(rows),
                pages_fetched=partition_count,
                page_size=self.page_size,
                max_pages=self.max_pages,
                complete=True,
                provider_verified=True,
                hash_partition_counts=counts,
                hash_partition_initial_total=total,
                hash_partition_final_total=final_total,
                query_execution=trace.receipt() if trace is not None else None,
            )
        raise RuntimeError(f"ARG query '{spec.name}' partition capacity or max_pages exceeded")

    def _query_hash_partitions(
        self,
        spec: QuerySpec,
        scope_ids: list[str],
        access_token: str,
        partition_count: int,
        *,
        trace: _ArgQueryTrace | None = None,
    ) -> tuple[list[dict], tuple[int, ...]]:
        rows: list[dict] = []
        counts: list[int] = []
        seen_ids: set[str] = set()
        for index in range(partition_count):
            partition_query = (
                f"{spec.query} | where {hash_partition_predicate(index, partition_count)}"
            )
            result = self._query_page(
                spec, scope_ids, access_token, query=partition_query
            )
            payload, page = result
            if trace is not None:
                trace.record(getattr(result, "query_digest", None))
            total = _arg_page_total(payload, page, spec.name)
            continuation = (
                _arg_continuation_token(payload, spec.name)
                if isinstance(payload, dict)
                else None
            )
            if total is None:
                raise RuntimeError(f"ARG query '{spec.name}' partition proof lacks provider metadata")
            if continuation is not None or total != len(page):
                raise _ArgPartitionOverflow
            if len(page) > self.page_size:
                raise TypeError(f"ARG query '{spec.name}' partition exceeds page size")
            for row in page:
                resource_id = row.get("id")
                try:
                    bucket = hash_partition_index(resource_id, partition_count)
                except (ValueError, UnicodeEncodeError):
                    raise TypeError(f"ARG query '{spec.name}' partition row has no valid ID") from None
                assert isinstance(resource_id, str)
                identity = resource_id.casefold()
                if bucket != index or identity in seen_ids:
                    raise TypeError(f"ARG query '{spec.name}' partition row is misplaced or duplicated")
                seen_ids.add(identity)
            rows.extend(page)
            counts.append(len(page))
        return rows, tuple(counts)

    def _access_token(self, spec: QuerySpec, scope_ids: list[str]) -> str:
        if not scope_ids:
            raise ValueError(f"ARG query '{spec.name}' requires at least one subscription scope")
        token = self.credential.get_token("https://management.azure.com/.default")
        access_token = getattr(token, "token", "")
        if not access_token:
            raise RuntimeError("Azure AD returned an empty access token for Azure Resource Graph")
        return access_token

    def _query_page(
        self,
        spec: QuerySpec,
        scope_ids: list[str],
        access_token: str,
        *,
        query: str | None = None,
        skip_token: str | None = None,
    ) -> tuple[object, list[dict]]:
        options: dict[str, Any] = {"$top": self.page_size}
        if skip_token:
            options["$skipToken"] = skip_token
        expected_scope = tuple(scope_ids)
        expected_options = dict(options)
        requester = self.requester
        response = self._post_with_retry(
            {
                "subscriptions": list(scope_ids),
                "query": query if query is not None else spec.query,
                "options": dict(options),
            },
            access_token,
        )
        if response.is_error:
            detail = response.text.strip() or f"HTTP {response.status_code}"
            raise RuntimeError(f"ARG query '{spec.name}' failed: {detail}")
        payload = response.json()
        page = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(page, list):
            raise TypeError(f"ARG query '{spec.name}' returned an invalid page")
        if any(not isinstance(item, dict) for item in page):
            raise TypeError(f"ARG query '{spec.name}' returned an invalid page row")
        digest = (
            sent_query_digest(
                response,
                endpoint=self.endpoint,
                api_version=self.api_version,
                scope_ids=expected_scope,
                options=expected_options,
            )
            if (
                spec.name == "resources"
                and self._query_identity_requester is not None
                and requester is self._query_identity_requester
                and self.requester is requester
            )
            else None
        )
        return _ArgPage(payload, page, digest)


class _ArgPartitionOverflow(Exception):
    pass


class AzureCostManagementClient:
    """Query actual costs with five throttle retries and a 120-second delay cap."""

    endpoint_template = (
        "https://management.azure.com/subscriptions/{subscription_id}/providers/"
        "Microsoft.CostManagement/query"
    )
    api_version = "2023-11-01"
    max_pages = 1000

    def __init__(
        self,
        credential: Any,
        *,
        timeout: int = 60,
        requester: HttpRequester | None = None,
        max_retries: int = 5,
        retry_sleep: Callable[[float], None] = time.sleep,
        max_workers: int = 4,
    ) -> None:
        self.credential = credential
        self.timeout = timeout
        self.requester = requester or httpx.request
        if max_retries < 0:
            raise ValueError("Cost Management max_retries cannot be negative")
        if max_workers < 1:
            raise ValueError("Cost Management max_workers must be positive")
        self.max_retries = max_retries
        self.retry_sleep = retry_sleep
        self.max_workers = max_workers

    def query_actual_costs(
        self,
        subscription_ids: list[str],
        *,
        end: datetime | None = None,
        lookback: timedelta = timedelta(days=30),
    ) -> list[dict[str, Any]]:
        result = self.query_actual_costs_with_status(
            subscription_ids, end=end, lookback=lookback
        )
        if result.failed_subscriptions and not result.completed_subscriptions:
            raise RuntimeError(
                "Cost Management query failed for every subscription in scope: "
                + ", ".join(result.failed_subscriptions)
            )
        return list(result.rows)

    def query_actual_costs_with_status(
        self,
        subscription_ids: list[str],
        *,
        end: datetime | None = None,
        lookback: timedelta = timedelta(days=30),
    ) -> CostQueryResult:
        """Return rows with per-subscription completion, even when every scope fails."""
        if not subscription_ids:
            raise ValueError("Cost Management query requires at least one subscription scope")
        if lookback.days < 1:
            raise ValueError("Cost Management lookback must be at least one day")

        token = self.credential.get_token("https://management.azure.com/.default")
        access_token = getattr(token, "token", "")
        if not access_token:
            raise RuntimeError("Azure AD returned an empty access token for Cost Management")

        end_date = (end or datetime.now(UTC)).astimezone(UTC).date()
        start_date = end_date - lookback + timedelta(days=1)
        rows: list[dict[str, Any]] = []
        completed: list[str] = []
        failures: list[str] = []
        retry_not_before: datetime | None = None
        retry_delay_invalid = False
        workers = max(1, min(self.max_workers, len(subscription_ids)))

        def query(subscription_id: str) -> list[dict[str, Any]]:
            return self._query_subscription(
                subscription_id,
                access_token=access_token,
                start=start_date,
                end=end_date,
            )

        # Cost Management throttles per subscription. Bounded concurrency
        # reduces wall-clock time while preserving failure isolation.
        with ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="cost-subscription"
        ) as executor:
            futures = {
                executor.submit(query, str(subscription_id)): str(subscription_id)
                for subscription_id in subscription_ids
            }
            for future in as_completed(futures):
                subscription_id = futures[future]
                try:
                    rows.extend(future.result())
                    completed.append(subscription_id)
                except (
                    RuntimeError,
                    TypeError,
                    ValueError,
                    OverflowError,
                    httpx.HTTPError,
                    httpx.InvalidURL,
                ) as exc:
                    failures.append(subscription_id)
                    # Other errors can quote the request URL, and with it a skiptoken.
                    detail = type(exc).__name__
                    if isinstance(exc, _CostQueryFailure):
                        detail = str(exc)
                        retry_delay_invalid |= exc.retry_delay_invalid
                        if exc.retry_not_before is not None:
                            retry_not_before = max(
                                retry_not_before or exc.retry_not_before, exc.retry_not_before
                            )
                    logger.warning(
                        "Cost Management query failed for subscription '%s'; "
                        "continuing with remaining subscriptions: %s",
                        subscription_id,
                        detail,
                    )
        return CostQueryResult(
            rows=tuple(rows),
            completed_subscriptions=tuple(sorted(completed)),
            failed_subscriptions=tuple(sorted(failures)),
            verified_subscriptions=tuple(sorted(completed)),
            retry_not_before=retry_not_before,
            retry_delay_invalid=retry_delay_invalid,
        )

    def _query_subscription(
        self,
        subscription_id: str,
        *,
        access_token: str,
        start: date,
        end: date,
    ) -> list[dict[str, Any]]:
        """Return rows only when every response page was read and valid."""
        url = self.endpoint_template.format(subscription_id=subscription_id)
        params: dict[str, str] | None = {"api-version": self.api_version}
        body = {
            "type": "ActualCost",
            "timeframe": "Custom",
            "timePeriod": {
                "from": start.isoformat(),
                "to": end.isoformat(),
            },
            "dataset": {
                "granularity": "Daily",
                "aggregation": {
                    "cost": {
                        "name": "PreTaxCost",
                        "function": "Sum",
                    }
                },
                # The Query API documents at most two group by clauses; the resource ID carries the group.
                "grouping": [
                    {"type": "Dimension", "name": "ResourceId"},
                    {"type": "Dimension", "name": "ServiceName"},
                ],
            },
        }
        rows: list[dict[str, Any]] = []
        seen_links: set[str] = set()
        for _ in range(self.max_pages):
            response = self._request_with_retry(
                url, access_token=access_token, body=body, params=params
            )
            if response.status_code != 200:
                raise self._response_failure(
                    subscription_id, response, first_page=params is not None
                )
            payload = response.json()
            properties = payload.get("properties") if isinstance(payload, dict) else None
            if not isinstance(properties, dict):
                raise _CostQueryFailure("Cost Management returned an invalid payload")
            rows.extend(_cost_page_rows(subscription_id, properties))

            link = properties.get("nextLink")
            if link is None or link == "":
                return _combine_cost_rows(rows)
            self._check_next_link(subscription_id, link)
            if link in seen_links:
                raise _CostQueryFailure("Cost Management repeated a nextLink")
            seen_links.add(link)
            # Assumption, unverifiable offline: nextLink takes a POST with the original body.
            # Sending no params keeps the link's own query string.
            url, params = link, None
        raise _CostQueryFailure("Cost Management exceeded the page limit")

    def _check_next_link(self, subscription_id: str, link: Any) -> None:
        """Keep the bearer token on this endpoint's host and this scope's query path."""
        if isinstance(link, str):
            expected = urlparse(self.endpoint_template.format(subscription_id=subscription_id))
            actual = urlparse(link)
            if (
                actual.scheme == "https"
                and actual.hostname == expected.hostname
                and actual.port in (None, 443)
                and actual.username is None
                and actual.password is None
                and not actual.fragment
                and not actual.params
                and actual.path.casefold() == expected.path.casefold()
            ):
                return
        raise _CostQueryFailure("Cost Management returned a rejected nextLink")

    def _response_failure(
        self, subscription_id: str, response: httpx.Response, *, first_page: bool
    ) -> _CostQueryFailure:
        retry_not_before, retry_delay_invalid = (
            _retry_boundary(response) if response.status_code in {429, 503} else (None, False)
        )
        # A later page's error body may echo the nextLink, so report only its status.
        detail = response.text.strip() if first_page and response.is_error else ""
        return _CostQueryFailure(
            f"Cost Management query for subscription '{subscription_id}' failed: "
            f"{detail or f'HTTP {response.status_code}'}",
            retry_not_before=retry_not_before,
            retry_delay_invalid=retry_delay_invalid,
        )

    def _request_with_retry(
        self,
        url: str,
        *,
        access_token: str,
        body: dict[str, Any],
        params: dict[str, str] | None,
    ) -> httpx.Response:
        query = {} if params is None else {"params": params}
        response: httpx.Response | None = None
        for attempt in range(self.max_retries + 1):
            response = self.requester(
                "POST",
                url,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=self.timeout,
                **query,
            )
            if response.status_code not in {429, 503} or attempt >= self.max_retries:
                return response
            delay = _retry_delay(response, attempt)
            logger.warning(
                "Cost Management HTTP %d; retry %d/%d in %.1fs",
                response.status_code, attempt + 1, self.max_retries, delay,
            )
            self.retry_sleep(delay)
        if response is None:
            raise RuntimeError("Cost Management request was not attempted")
        return response


#: Platform metrics available for VMs without a guest agent. "Percentage CPU"
#: is the closest platform signal to OS-level CPU utilization; there is no
#: platform-metric equivalent for memory or disk-space utilization, which
#: require Azure Monitor Agent + Log Analytics guest performance counters.
VM_METRIC_NAMES: tuple[str, ...] = (
    "Percentage CPU",
    "Network In Total",
    "Network Out Total",
    "Disk Read Bytes",
    "Disk Write Bytes",
    "OS Disk Queue Depth",
)

#: Platform metrics available for Azure Container Apps. Container Apps emit
#: direct platform metrics for CPU % and Memory %, as well as network I/O.
CONTAINER_APP_METRIC_NAMES: tuple[str, ...] = (
    "CpuPercentage",
    "MemoryPercentage",
    "RxBytes",
    "TxBytes",
)


class AzureMonitorMetricsClient:
    """Query the Azure Monitor Metrics REST API for one resource's platform metrics."""

    endpoint_template = "https://management.azure.com/{resource_id}/providers/microsoft.insights/metrics"
    api_version = "2018-01-01"
    metrics_scope = "https://management.azure.com/.default"

    def __init__(
        self,
        credential: Any,
        *,
        timeout: int = 30,
        requester: HttpRequester | None = None,
        max_retries: int = 3,
        retry_sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.credential = credential
        self.timeout = timeout
        self.requester = requester or httpx.request
        if max_retries < 0:
            raise ValueError("Monitor Metrics max_retries cannot be negative")
        self.max_retries = max_retries
        self.retry_sleep = retry_sleep

    def query_resource_metrics(
        self,
        resource_id: str,
        *,
        metric_names: tuple[str, ...] = VM_METRIC_NAMES,
        end: datetime | None = None,
        lookback: timedelta = timedelta(hours=1),
        interval: str = "PT5M",
    ) -> dict[str, Any]:
        """Fetch the latest platform metric values for a single resource.

        Returns a dict keyed by metric name, each holding the most recent
        non-null data point plus its unit, or ``None`` when Azure Monitor has
        no recent data for that metric (e.g. a stopped VM, or a metric that
        does not apply to the resource type).
        """
        if not resource_id.strip():
            raise ValueError("Monitor Metrics query requires a resource id")
        if not metric_names:
            raise ValueError("Monitor Metrics query requires at least one metric name")

        token = self.credential.get_token(self.metrics_scope)
        access_token = getattr(token, "token", "")
        if not access_token:
            raise RuntimeError("Azure AD returned an empty access token for Monitor Metrics")

        end_time = (end or datetime.now(UTC)).astimezone(UTC)
        start_time = end_time - lookback
        response = self._request_with_retry(
            resource_id,
            access_token=access_token,
            metric_names=metric_names,
            start=start_time,
            end=end_time,
            interval=interval,
        )
        if response.is_error:
            detail = response.text.strip()[:512] or f"HTTP {response.status_code}"
            raise RuntimeError(f"Monitor Metrics query for '{resource_id}' failed: {detail}")
        payload = _load_json(response.text or "{}", "Monitor Metrics")
        return _parse_metrics_payload(payload)

    def _request_with_retry(
        self,
        resource_id: str,
        *,
        access_token: str,
        metric_names: tuple[str, ...],
        start: datetime,
        end: datetime,
        interval: str,
    ) -> httpx.Response:
        response: httpx.Response | None = None
        # Azure Monitor's Metrics API rejects a literal "+00:00" UTC offset in
        # the timespan query parameter with a BadRequest ("Detected invalid
        # time interval input") once the "+" survives transport as a raw
        # character instead of being percent-encoded — some intermediary
        # (e.g. an ASGI test client or proxy) can decode it back to a space
        # per application/x-www-form-urlencoded rules. Using the "Z" suffix
        # (equivalent to +00:00 for UTC) sidesteps this entirely.
        params = {
            "api-version": self.api_version,
            "metricnames": ",".join(metric_names),
            "timespan": f"{_iso_z(start)}/{_iso_z(end)}",
            "interval": interval,
            "aggregation": "Average",
        }
        for attempt in range(self.max_retries + 1):
            response = self.requester(
                "GET",
                self.endpoint_template.format(resource_id=resource_id.lstrip("/")),
                params=params,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=self.timeout,
            )
            if response.status_code not in {429, 503} or attempt >= self.max_retries:
                return response
            self.retry_sleep(_retry_delay(response, attempt))
        if response is None:
            raise RuntimeError("Monitor Metrics request was not attempted")
        return response


def _iso_z(value: datetime) -> str:
    """Format a timezone-aware UTC datetime with a "Z" suffix rather than
    "+00:00", so the timespan query parameter never contains a literal "+"
    character (see the comment at its call site)."""
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_metrics_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse an Azure Monitor Metrics list response into a per-metric dict.

    Each entry keeps both the most recent non-null value (for status/threshold
    checks and the data table) and the full ordered series of
    ``{timestamp, value}`` points across the queried window (for trend
    charts). The series is intentionally the full timeseries the platform
    Metrics API already returned in this single call -- no extra requests are
    needed to plot a trend line.
    """
    metrics = payload.get("value") if isinstance(payload, dict) else None
    if not isinstance(metrics, list):
        return {}
    result: dict[str, Any] = {}
    for metric in metrics:
        if not isinstance(metric, dict):
            continue
        name = ((metric.get("name") or {}).get("value")) if isinstance(metric.get("name"), dict) else None
        if not name:
            continue
        unit = str(metric.get("unit") or "")
        timeseries = metric.get("timeseries") or []
        latest_value: float | None = None
        latest_timestamp = ""
        points: list[dict[str, Any]] = []
        if isinstance(timeseries, list):
            for series in timeseries:
                if not isinstance(series, dict):
                    continue
                for point in series.get("data") or []:
                    if not isinstance(point, dict):
                        continue
                    value = point.get("average")
                    if value is None:
                        continue
                    latest_value = float(value)
                    latest_timestamp = str(point.get("timeStamp") or "")
                    points.append({"timestamp": latest_timestamp, "value": latest_value})
        result[str(name)] = {
            "value": latest_value,
            "unit": unit,
            "timestamp": latest_timestamp,
            "series": points,
        }
    return result


def _cost_page_rows(subscription_id: str, properties: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse one query page, refusing any value that would be published as zero or blank."""
    raw_columns = properties.get("columns")
    raw_rows = properties.get("rows")
    if not isinstance(raw_rows, list) or any(not isinstance(raw, list) for raw in raw_rows):
        raise _CostQueryFailure("Cost Management returned an invalid rows payload")
    if not isinstance(raw_columns, list) or any(
        not isinstance(column, dict) or not isinstance(column.get("name"), str) or not column["name"]
        for column in raw_columns
    ):
        raise _CostQueryFailure("Cost Management returned invalid columns")
    if not raw_rows:
        return []
    columns = [column["name"] for column in raw_columns]
    cost_name = "PreTaxCost" if "PreTaxCost" in columns else "Cost"
    required = {cost_name, "UsageDate", "ResourceId", "ServiceName", "Currency"}
    if len(set(columns)) != len(columns) or not required <= set(columns):
        raise _CostQueryFailure("Cost Management returned invalid columns")
    rows: list[dict[str, Any]] = []
    for raw in raw_rows:
        if len(raw) != len(columns):
            raise _CostQueryFailure("Cost Management returned a row of the wrong length")
        row = _cost_row(subscription_id, columns, raw)
        cost = row["properties"][cost_name]
        if type(cost) not in (int, float) or not math.isfinite(cost):
            raise _CostQueryFailure("Cost Management returned an invalid cost")
        try:
            date.fromisoformat(row["usageDate"])
        except ValueError:
            raise _CostQueryFailure("Cost Management returned an invalid usage date") from None
        rows.append(row)
    return rows


def _combine_cost_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add up rows that differ only in ID casing, which would share one CostActual ID."""
    seen: set[tuple[str, str, str, str]] = set()
    combined: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for row in rows:
        exact = (row["usageDate"], row["resourceId"], row["resourceGroup"], row["serviceName"])
        # Each group is returned once, so adding an exact repeat would double-count it.
        if exact in seen:
            raise _CostQueryFailure("Cost Management repeated a cost row")
        seen.add(exact)
        key = (exact[0], exact[1].lower(), exact[2].lower(), exact[3])
        kept = combined.setdefault(key, row)
        if kept is row:
            continue
        if kept["currency"] != row["currency"]:
            raise _CostQueryFailure("Cost Management returned mixed currencies for one cost row")
        kept["cost"] += row["cost"]
        kept["properties"]["PreTaxCost" if "PreTaxCost" in kept["properties"] else "Cost"] = kept[
            "cost"
        ]
    return list(combined.values())


def _arm_resource_group(resource_id: str) -> str:
    """The resource group in an ARM resource ID; charges outside a group have none.

    Lowercased because it is part of the CostActual ID, and ID casing can differ between runs.
    """
    segments = resource_id.strip("/").split("/")
    if len(segments) > 3 and segments[2].casefold() == "resourcegroups":
        return segments[3].lower()
    return ""


def _cost_row(subscription_id: str, columns: list[str], raw: list[Any]) -> dict[str, Any]:
    values = {name: raw[index] for index, name in enumerate(columns) if index < len(raw)}
    cost = values.get("PreTaxCost")
    if cost is None or cost == "":
        cost = values.get("Cost") or 0
    return {
        "subscriptionId": subscription_id,
        "usageDate": _cost_usage_date(values.get("UsageDate")),
        "cost": cost,
        "currency": str(values.get("Currency") or ""),
        "resourceId": str(values.get("ResourceId") or ""),
        "resourceGroup": _arm_resource_group(str(values.get("ResourceId") or "")),
        "serviceName": str(values.get("ServiceName") or ""),
        "billingPeriodStart": values.get("BillingPeriodStartDate") or "",
        "billingPeriodEnd": values.get("BillingPeriodEndDate") or "",
        "properties": values,
    }


def _cost_usage_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


def _diagnostic_settings_path(
    resource_id: str,
    authorized_subscription_ids: set[str],
) -> str:
    if not isinstance(resource_id, str) or not resource_id.startswith("/"):
        raise ValueError("Diagnostic Settings require a canonical ARM resource ID")
    if any(char in resource_id for char in ("?", "#", "\\")):
        raise ValueError("Diagnostic Settings resource ID contains unsafe path data")
    segments = resource_id.strip("/").split("/")
    lowered = [segment.casefold() for segment in segments]
    if (
        len(segments) < 8
        or lowered[0] != "subscriptions"
        or lowered[2] != "resourcegroups"
        or lowered[4] != "providers"
        or not segments[1]
        or not segments[3]
        or not segments[5]
        or not segments[6]
        or not segments[7]
        or len(segments) % 2 != 0
        or any(
            not segment
            or segment in {".", ".."}
            or any(ord(char) < 32 for char in segment)
            for segment in segments
        )
    ):
        raise ValueError("Diagnostic Settings require a resource-group ARM resource")
    if segments[1].casefold() not in {
        value.casefold() for value in authorized_subscription_ids
    }:
        raise PermissionError(
            "Diagnostic Settings resource is outside authorized scope"
        )
    encoded = "/".join(quote(segment, safe="-._~") for segment in segments)
    return f"/{encoded}/providers/Microsoft.Insights/diagnosticSettings"


def _validated_diagnostic_next_link(
    value: str,
    *,
    expected_path: str,
    endpoint: str,
    api_version: str,
) -> str:
    parsed = urlparse(value)
    expected = urlparse(endpoint)
    query = parse_qs(parsed.query, keep_blank_values=True)
    allowed_query = {"api-version", "$skiptoken", "$top", "$skip"}
    if (
        parsed.scheme != "https"
        or parsed.hostname != expected.hostname
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path != expected_path
        or parsed.fragment
        or {key.casefold() for key in query} - allowed_query
        or query.get("api-version") != [api_version]
        or any(
            not item
            for key, values in query.items()
            if key.casefold() != "api-version"
            for item in values
        )
    ):
        raise DiagnosticSettingsReadError(
            "Azure returned an unsafe Diagnostic Settings continuation link."
        )
    return value


def _retry_delay(response: httpx.Response, attempt: int) -> float:
    # Cost Management does not always send a standard ``Retry-After``; its
    # throttling budget is published through vendor-specific headers instead,
    # and ignoring them made the client retry far sooner than the service
    # allows, burning the whole retry budget on guaranteed-429 attempts.
    for header in (
        "Retry-After",
        "x-ms-ratelimit-microsoft.costmanagement-entity-retry-after",
        "x-ms-ratelimit-microsoft.costmanagement-tenant-retry-after",
        "x-ms-ratelimit-microsoft.costmanagement-client-retry-after",
    ):
        raw = response.headers.get(header)
        if not raw:
            continue
        try:
            delay = float(raw)
        except ValueError:
            continue
        if math.isfinite(delay):
            return min(max(delay, 0.0), 120.0)
    return min(2.0**attempt, 30.0)


def _retry_boundary(response: httpx.Response) -> tuple[datetime | None, bool]:
    """The uncapped time a throttled response allows a retry, and whether a header was unusable."""
    now = datetime.now(UTC)
    boundary: datetime | None = None
    invalid = False
    for header in (
        "Retry-After",
        "x-ms-ratelimit-microsoft.costmanagement-entity-retry-after",
        "x-ms-ratelimit-microsoft.costmanagement-tenant-retry-after",
        "x-ms-ratelimit-microsoft.costmanagement-client-retry-after",
    ):
        raw = response.headers.get(header)
        if raw is None:
            continue
        try:
            try:
                seconds = float(raw)
            except ValueError:
                # Only Retry-After may be an HTTP-date (RFC 9110); a past date means no delay.
                if header != "Retry-After":
                    raise
                moment = parsedate_to_datetime(raw)
                if moment.tzinfo is None:
                    raise ValueError("retry date has no timezone") from None
                seconds = max((moment - now).total_seconds(), 0.0)
            if not math.isfinite(seconds) or seconds < 0:
                raise ValueError("retry delay is out of range")
            candidate = now + timedelta(seconds=seconds)
        except (ValueError, OverflowError):
            invalid = True
            continue
        boundary = candidate if boundary is None else max(boundary, candidate)
    return boundary, invalid


def _load_json(text: str, source: str) -> dict:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{source} returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise TypeError(f"{source} returned a non-object payload")
    return payload
