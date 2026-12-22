"""Secret-free ARM ingress control core; no credentials or live CLI entry point."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import Enum
from threading import Lock
from typing import Literal, NoReturn, Protocol
from urllib.parse import urlsplit

_API_VERSION = "2024-03-01"
_AUTHORITY = "https://management.azure.com"
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_APP_ID = re.compile(
    rf"/subscriptions/({_UUID})/resourceGroups/([A-Za-z0-9_.()-]+)/"
    r"providers/Microsoft\.App/containerApps/([a-z][a-z0-9-]{0,30}[a-z0-9])",
    re.IGNORECASE,
)
_PENDING = frozenset({"Accepted", "InProgress", "Running", "Updating"})
Action = Literal["enable", "disable"]
_CONTROLLERS: dict[str, IngressController] = {}
_CONTROLLER_REGISTRY_LOCK = Lock()


class Outcome(str, Enum):
    """Sanitized operation or control-plane verification state."""

    SUBMITTING = "submitting"
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNRESOLVED = "unresolved"
    VERIFIED = "control_plane_verified"


@dataclass(frozen=True)
class AppTarget:
    """One exact target from an independently reviewed, hash-bound manifest."""

    resource_id: str
    environment_id: str
    location: str
    public_fqdn: str
    port: int

    def __post_init__(self) -> None:
        match = _APP_ID.fullmatch(self.resource_id)
        if (
            match is None
            or "--" in match[3]
            or match[2] in {".", ".."}
            or re.fullmatch(r"[a-z0-9]+", self.location) is None
            or not self.environment_id.casefold().startswith(
                f"/subscriptions/{match[1]}/resourcegroups/".casefold()
            )
            or re.fullmatch(
                rf"/subscriptions/{_UUID}/resourceGroups/[A-Za-z0-9_.()-]+/"
                r"providers/Microsoft\.App/managedEnvironments/[A-Za-z0-9_-]+",
                self.environment_id,
                re.IGNORECASE,
            ) is None
            or self.environment_id.split("/")[4] in {".", ".."}
            or len(self.public_fqdn) > 253
            or not self.public_fqdn.startswith(f"{match[3]}.")
            or any(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) is None
                for label in self.public_fqdn.split(".")
            )
            or type(self.port) is not int
            or not 1 <= self.port <= 65535
        ):
            raise ValueError("Invalid pilot ingress target")


@dataclass(frozen=True)
class ArmResponse:
    """In-memory transport response; response bodies never enter receipts."""

    status_code: int
    headers: tuple[tuple[str, str], ...] = ()
    body: object = field(default=None, repr=False)


class TransportFailure(RuntimeError):
    """A transport adapter must replace sensitive network errors with this error."""


class ArmTransport(Protocol):
    """Injected bounded transport; adapters must not follow redirects or retry writes."""

    async def request(
        self, method: str, url: str, payload: Mapping[str, object] | None, timeout: float
    ) -> ArmResponse:
        """Issue exactly one request without retaining credentials or raw responses."""
        ...


@dataclass(frozen=True)
class Receipt:
    """Record before submission and after observations in a protected durable journal."""

    resource_id: str
    target: AppTarget
    action: Action
    outcome: Outcome
    operation_terminal: bool
    terminal_result: Literal["succeeded", "failed"] | None
    writes_blocked: bool
    verification_pending: bool
    operation_url: str | None = field(default=None, repr=False)
    polling_header: str | None = None
    retry_after_seconds: int | None = None


class IngressControlError(RuntimeError):
    """A sanitized failure; terminal operation status is not closure verification."""

    def __init__(self, code: str, receipt: Receipt) -> None:
        super().__init__(code)
        self.receipt = receipt


class JournalWriteError(RuntimeError):
    """The journal failed; the controller remains fenced against new writes."""


class IngressController:
    """Own one app's writes and retain unresolved operations for read-only resume.

    Only one controller per canonical app ID may be constructed in this process.
    This is not a distributed lock or deployment approval.
    The caller must enforce the reviewed writer window and durably retain receipts.
    On restart, ``restore`` must be the latest authenticated durable receipt for
    this exact target; a missing or stale receipt cannot establish safety.
    """

    def __init__(
        self,
        target: AppTarget,
        transport: ArmTransport,
        record: Callable[[Receipt], None],
        *,
        location_completion_qualified: bool = False,
        restore: Receipt | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if type(location_completion_qualified) is not bool:
            raise ValueError("Invalid Location qualification setting")
        self.target = target
        self.transport = transport
        self.record = record
        self.location_completion_qualified = location_completion_qualified
        self.clock = clock
        self.sleep = sleep
        self._lock = asyncio.Lock()
        self._blocked = False
        self._terminal = False
        self._terminal_result: Literal["succeeded", "failed"] | None = None
        self._verification_pending = False
        self._action: Action = "disable"
        self._url: str | None = None
        self._mode: str | None = None
        self._next_poll_at = 0.0
        self._retry_after_seconds: int | None = None
        if restore is not None:
            self._restore(restore)
        with _CONTROLLER_REGISTRY_LOCK:
            key = target.resource_id.casefold()
            if key in _CONTROLLERS:
                raise ValueError("A controller already owns this pilot app")
            # Keep ownership even if a caller drops an unresolved controller.
            _CONTROLLERS[key] = self

    def _snapshot(self, outcome: Outcome, *, writes_blocked: bool | None = None) -> Receipt:
        return Receipt(
            self.target.resource_id,
            self.target,
            self._action,
            outcome,
            self._terminal,
            self._terminal_result,
            self._blocked if writes_blocked is None else writes_blocked,
            self._verification_pending,
            self._url,
            self._mode,
            self._retry_after_seconds,
        )

    def _emit(self, outcome: Outcome, *, writes_blocked: bool | None = None) -> Receipt:
        receipt = self._snapshot(outcome, writes_blocked=writes_blocked)
        try:
            self.record(receipt)
        except Exception:  # noqa: BLE001
            self._blocked = True
            raise JournalWriteError("Pilot ingress journal write failed") from None
        return receipt

    def _fail(
        self, code: str, *, terminal: bool = False, unblock: bool = True
    ) -> NoReturn:
        if terminal:
            self._terminal = True
            self._terminal_result = "failed"
            self._verification_pending = False
        outcome = Outcome.FAILED if terminal else Outcome.UNRESOLVED
        blocked = not unblock if terminal else self._blocked
        receipt = self._emit(outcome, writes_blocked=blocked)
        self._blocked = blocked
        raise IngressControlError(code, receipt) from None

    def _headers(self, response: ArmResponse) -> dict[str, str]:
        headers: dict[str, str] = {}
        for key, value in response.headers:
            key = key.lower()
            if key in {"azure-asyncoperation", "location", "retry-after"}:
                if key in headers:
                    self._fail("duplicate_control_header")
                headers[key] = value
        return headers

    def _operation_url_valid(self, url: str) -> bool:
        match = _APP_ID.fullmatch(self.target.resource_id)
        assert match is not None
        path = (
            rf"/subscriptions/{re.escape(match[1])}/providers/Microsoft\.App/locations/"
            rf"{re.escape(self.target.location)}/containerappOperationResults/{_UUID}"
        )
        try:
            parsed = urlsplit(url)
            return (
                len(url) <= 8192
                and url == url.strip()
                and not any(character.isspace() or ord(character) < 32 for character in url)
                and "%" not in url
                and "\\" not in url
                and parsed.scheme == "https"
                and parsed.netloc == "management.azure.com"
                and re.fullmatch(path, parsed.path, re.IGNORECASE) is not None
                and parsed.query == f"api-version={_API_VERSION}"
                and not parsed.fragment
            )
        except ValueError:
            return False

    def _validate_operation_url(self, url: str) -> None:
        if not self._operation_url_valid(url):
            self._fail("unqualified_operation_url")

    def _restore(self, receipt: Receipt) -> None:
        if (
            type(receipt) is not Receipt
            or receipt.target != self.target
            or receipt.resource_id != self.target.resource_id
            or receipt.action not in ("enable", "disable")
            or not isinstance(receipt.outcome, Outcome)
            or type(receipt.operation_terminal) is not bool
            or receipt.terminal_result not in (None, "succeeded", "failed")
            or (receipt.operation_terminal != (receipt.terminal_result is not None))
            or type(receipt.writes_blocked) is not bool
            or type(receipt.verification_pending) is not bool
            or receipt.polling_header not in (None, "azure-asyncoperation", "location")
            or (
                receipt.retry_after_seconds is not None
                and (
                    type(receipt.retry_after_seconds) is not int
                    or not 1 <= receipt.retry_after_seconds <= 999999
                )
            )
            or (
                receipt.operation_url is not None
                and (
                    not isinstance(receipt.operation_url, str)
                    or receipt.polling_header is None
                    or not self._operation_url_valid(receipt.operation_url)
                )
            )
            or (receipt.verification_pending and (
                not receipt.writes_blocked or receipt.terminal_result != "succeeded"
            ))
            or (receipt.terminal_result == "succeeded" and receipt.writes_blocked
                and not receipt.verification_pending)
            or (not receipt.writes_blocked and (
                not receipt.operation_terminal
                or receipt.outcome not in (Outcome.VERIFIED, Outcome.FAILED)
            ))
            or (receipt.outcome is Outcome.VERIFIED and (
                receipt.writes_blocked or receipt.verification_pending
                or receipt.terminal_result != "succeeded"
            ))
            or (receipt.outcome is Outcome.SUCCEEDED and not receipt.verification_pending)
            or (receipt.outcome is Outcome.FAILED and (
                receipt.terminal_result != "failed" or receipt.verification_pending
            ))
            or (receipt.outcome is Outcome.PENDING and (
                receipt.operation_terminal or not receipt.writes_blocked
                or receipt.operation_url is None or receipt.retry_after_seconds is None
            ))
            or (receipt.outcome is Outcome.SUBMITTING and (
                receipt.operation_terminal or not receipt.writes_blocked
                or receipt.operation_url is not None
            ))
        ):
            raise ValueError("Invalid pilot ingress recovery receipt")
        self._action = receipt.action
        self._terminal = receipt.operation_terminal
        self._terminal_result = receipt.terminal_result
        self._blocked = receipt.writes_blocked
        self._verification_pending = receipt.verification_pending
        self._url = receipt.operation_url
        self._mode = receipt.polling_header
        self._retry_after_seconds = receipt.retry_after_seconds
        self._next_poll_at = (
            self.clock() + receipt.retry_after_seconds
            if receipt.retry_after_seconds is not None else float("inf")
        )

    async def _request(
        self, method: str, url: str, payload: Mapping[str, object] | None, deadline: float
    ) -> ArmResponse:
        remaining = deadline - self.clock()
        if remaining <= 0:
            raise TimeoutError
        timeout = min(20.0, remaining)
        request_deadline = self.clock() + timeout
        async with asyncio.timeout(timeout):
            response = await self.transport.request(method, url, payload, timeout)
        if self.clock() >= min(deadline, request_deadline):
            raise TimeoutError
        return response

    def _complete(self, status: object) -> bool:
        if status == "Succeeded":
            self._terminal = True
            self._terminal_result = "succeeded"
            self._verification_pending = True
            self._emit(Outcome.SUCCEEDED)
            return True
        if status in ("Failed", "Canceled"):
            self._fail("operation_failed", terminal=True)
        if isinstance(status, str) and status in _PENDING:
            return False
        self._fail("unknown_operation_state")

    def _schedule(self, headers: Mapping[str, str]) -> None:
        value = headers.get("retry-after")
        if value is not None and re.fullmatch(r"[0-9]{1,6}", value) is None:
            self._next_poll_at = float("inf")
            self._retry_after_seconds = None
            self._fail("invalid_retry_after")
        self._retry_after_seconds = max(1, int(value)) if value is not None else 2
        self._next_poll_at = self.clock() + self._retry_after_seconds

    async def _poll(self, deadline: float) -> None:
        assert self._url is not None
        while True:
            delay = max(0.0, self._next_poll_at - self.clock())
            if delay >= deadline - self.clock():
                raise TimeoutError
            await self.sleep(delay)
            response = await self._request("GET", self._url, None, deadline)
            headers = self._headers(response)
            for name in ("azure-asyncoperation", "location"):
                if name in headers and headers[name] != self._url:
                    self._fail("changed_operation_handle")
            if self._mode == "azure-asyncoperation" and response.status_code == 200:
                body = response.body if isinstance(response.body, dict) else {}
                status = body.get("status")
                if status == "Succeeded" and body.get("error") is not None:
                    self._fail("contradictory_operation_completion")
                if self._complete(status):
                    return
            elif self._mode == "location" and response.status_code == 202:
                pass
            elif (
                self._mode == "location"
                and self.location_completion_qualified
                and response.status_code in {200, 204}
            ):
                if isinstance(response.body, dict):
                    properties = response.body.get("properties")
                    status = response.body.get("status")
                    if isinstance(properties, dict) and "provisioningState" in properties:
                        status = properties["provisioningState"]
                    if response.body.get("error") is not None or (
                        status is not None and status != "Succeeded"
                    ):
                        self._fail("contradictory_location_completion")
                self._complete("Succeeded")
                return
            else:
                self._fail("unqualified_poll_response")
            self._schedule(headers)
            self._emit(Outcome.PENDING)

    async def _verify(self, deadline: float) -> Receipt:
        url = f"{_AUTHORITY}{self.target.resource_id}?api-version={_API_VERSION}"
        response = await self._request("GET", url, None, deadline)
        body = response.body
        if response.status_code != 200 or not isinstance(body, dict):
            self._fail("app_readback_failed")
        properties = body.get("properties")
        if not isinstance(properties, dict):
            self._fail("invalid_app_readback")
        configuration = properties.get("configuration")
        environment = properties.get("environmentId", properties.get("managedEnvironmentId"))
        if (
            not isinstance(body.get("id"), str)
            or body["id"].casefold() != self.target.resource_id.casefold()
            or body.get("location") != self.target.location
            or not isinstance(environment, str)
            or environment.casefold() != self.target.environment_id.casefold()
            or properties.get("provisioningState") != "Succeeded"
            or not isinstance(configuration, dict)
            or "ingress" not in configuration
        ):
            self._fail("app_readback_mismatch")
        ingress = configuration.get("ingress")
        if self._action == "disable":
            valid = ingress is None
        else:
            valid = (
                isinstance(ingress, dict)
                and ingress.get("external") is True
                and ingress.get("fqdn") == self.target.public_fqdn
                and ingress.get("targetPort") == self.target.port
                and ingress.get("allowInsecure") is False
                and ingress.get("transport") == "auto"
            )
        if not valid:
            self._fail("ingress_readback_mismatch")
        self._verification_pending = False
        try:
            receipt = self._emit(Outcome.VERIFIED, writes_blocked=False)
        except JournalWriteError:
            self._verification_pending = True
            raise
        if self.clock() >= deadline:
            self._verification_pending = True
            raise TimeoutError
        self._blocked = False
        return receipt

    async def _finish(self, deadline: float) -> Receipt:
        try:
            if not self._verification_pending:
                await self._poll(deadline)
            return await self._verify(deadline)
        except (TimeoutError, TransportFailure):
            self._fail("operation_or_verification_unresolved")

    @asynccontextmanager
    async def _exclusive(self, deadline: float) -> AsyncIterator[None]:
        try:
            async with asyncio.timeout(max(0.0, deadline - self.clock())):
                async with self._lock:
                    if self.clock() >= deadline:
                        raise TimeoutError
                    yield
        except TimeoutError:
            raise IngressControlError(
                "invocation_deadline_exceeded", self._snapshot(Outcome.UNRESOLVED)
            ) from None

    async def change(self, action: Action) -> Receipt:
        """Submit one minimal PATCH, track it, and verify only control-plane state."""
        deadline = self.clock() + 120.0
        if action not in ("enable", "disable"):
            raise ValueError("Invalid ingress action")
        async with self._exclusive(deadline):
            if self._blocked:
                self._fail("previous_operation_unresolved")
            self._action = action
            self._url = self._mode = None
            self._next_poll_at = 0.0
            self._retry_after_seconds = None
            self._terminal = False
            self._terminal_result = None
            self._verification_pending = False
            self._blocked = True
            self._emit(Outcome.SUBMITTING)
            ingress = None if action == "disable" else {
                "external": True,
                "targetPort": self.target.port,
                "transport": "auto",
                "allowInsecure": False,
            }
            payload = {
                "location": self.target.location,
                "properties": {"configuration": {"ingress": ingress}},
            }
            url = f"{_AUTHORITY}{self.target.resource_id}?api-version={_API_VERSION}"
            try:
                response = await self._request("PATCH", url, payload, deadline)
                headers = self._headers(response)
                if response.status_code == 409:
                    self._fail("mutation_conflict", terminal=True, unblock=False)
                if response.status_code == 200:
                    if "azure-asyncoperation" in headers or "location" in headers:
                        self._fail("ambiguous_synchronous_response")
                    body = response.body
                    properties = body.get("properties") if isinstance(body, dict) else None
                    status = properties.get("provisioningState") if isinstance(properties, dict) else None
                    if status == "Succeeded" and body.get("error") is not None:
                        self._fail("contradictory_operation_completion")
                    if not self._complete(status):
                        self._fail("nonterminal_synchronous_response")
                    return await self._verify(deadline)
                if response.status_code != 202:
                    self._fail("unexpected_mutation_response")
                self._mode = (
                    "azure-asyncoperation" if "azure-asyncoperation" in headers else "location"
                )
                handle = headers.get(self._mode)
                if not handle:
                    self._fail("missing_operation_handle")
                self._validate_operation_url(handle)
                self._url = handle
                self._schedule(headers)
                self._emit(Outcome.PENDING)
                return await self._finish(deadline)
            except (TimeoutError, TransportFailure):
                self._fail("operation_or_verification_unresolved")
            except asyncio.CancelledError:
                self._emit(Outcome.UNRESOLVED)
                raise

    async def resume(self) -> Receipt:
        """Observe a known unresolved handle without resubmitting its mutation."""
        deadline = self.clock() + 120.0
        async with self._exclusive(deadline):
            if not self._blocked or (
                self._url is None and not self._verification_pending
            ):
                raise IngressControlError(
                    "no_resumable_operation", self._snapshot(Outcome.UNRESOLVED)
                ) from None
            try:
                return await self._finish(deadline)
            except asyncio.CancelledError:
                self._emit(Outcome.UNRESOLVED)
                raise
