"""Opt-in, privacy-bounded execution observations; never a release receipt."""

from __future__ import annotations

import contextvars
import logging
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

_LOGGER = logging.getLogger(__name__)
_CURRENT: contextvars.ContextVar[RequestEvidence | None] = contextvars.ContextVar(
    "execution_evidence", default=None
)
_STAGE: contextvars.ContextVar[str] = contextvars.ContextVar("execution_stage", default="other")
EvidenceSink = Callable[[Mapping[str, Any]], None]


class RequestEvidence:
    """Emit ordered observations to a non-blocking, protected internal sink."""

    def __init__(self, sink: EvidenceSink) -> None:
        self.request_id = uuid.uuid4().hex
        self._sink = sink
        self._lock = threading.RLock()
        self._sequence = 0
        self._workers = 0
        self._request_finished = False
        self._closed = False
        self._failed = False
        self._canonical_entered = False
        self._emit("request_started")

    def _emit(self, kind: str, **fields: Any) -> None:
        with self._lock:
            if self._failed:
                return
            self._sequence += 1
            event = {
                "schema_version": 1,
                "request_id": self.request_id,
                "sequence": self._sequence,
                "kind": kind,
                **fields,
            }
            try:
                self._sink(event)
            except Exception:  # noqa: BLE001 - optional evidence must not alter the request
                self._failed = True
                _LOGGER.warning("Execution evidence sink failed; observations are incomplete")

    def branch(self, branch: str) -> None:
        if branch != "canonical_service_entered":
            raise ValueError("invalid observed branch")
        with self._lock:
            self._canonical_entered = True
            self._emit("branch", branch=branch)

    def decision(self, source: str, decision: str) -> None:
        self._emit("planner_decision", source=source, decision=decision)

    def begin_worker(self) -> None:
        with self._lock:
            self._workers += 1
            self._emit("worker_started")

    def end_worker(self) -> None:
        with self._lock:
            self._workers -= 1
            self._emit("worker_finished")
            self._close_if_finished()

    def finish_request(self) -> None:
        with self._lock:
            self._request_finished = True
            self._emit("request_finished")
            self._close_if_finished()

    def _close_if_finished(self) -> None:
        if self._request_finished and not self._workers and not self._closed:
            self._closed = True
            # This slice does not establish prices, complete tool coverage, or
            # independent durable retention, even when every observation arrives.
            self._emit(
                "observations_finished",
                canonical_entered=self._canonical_entered,
                coverage_complete=False,
                spend_status="unknown",
                decision="HOLD",
            )


@contextmanager
def request_evidence(sink: EvidenceSink) -> Iterator[RequestEvidence]:
    evidence = RequestEvidence(sink)
    token = _CURRENT.set(evidence)
    try:
        yield evidence
    finally:
        evidence.finish_request()
        _CURRENT.reset(token)


def current_evidence() -> RequestEvidence | None:
    return _CURRENT.get()


@contextmanager
def stage(name: str) -> Iterator[None]:
    if name not in {"planner", "narrator"}:
        raise ValueError("invalid execution evidence stage")
    if current_evidence() is None:
        yield
        return
    token = _STAGE.set(name)
    try:
        yield
    finally:
        _STAGE.reset(token)


def record_branch(branch: str) -> None:
    evidence = current_evidence()
    if evidence is not None:
        evidence.branch(branch)


def record_decision(source: str, decision: str) -> None:
    evidence = current_evidence()
    if evidence is not None:
        evidence.decision(source, decision)


class Attempt:
    def __init__(self, evidence: RequestEvidence | None, transport: str) -> None:
        self._evidence = evidence
        self._id = uuid.uuid4().hex if evidence is not None else ""
        self._transport = transport
        self._stage = _STAGE.get()
        self._usage: dict[str, int] = {}
        if evidence is not None:
            evidence._emit(
                "attempt_started", attempt_id=self._id, transport=transport, stage=self._stage
            )

    def observe(self, response: Any) -> None:
        if self._evidence is None or self._transport != "rest" or not isinstance(response, Mapping):
            return
        usage = response.get("usage")
        if not isinstance(usage, Mapping):
            return
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            value = usage.get(key)
            if type(value) is int and 0 <= value <= 1_000_000_000:
                self._usage[key] = value

    def finish(self, outcome: str) -> None:
        if self._evidence is not None:
            self._evidence._emit(
                "attempt_finished",
                attempt_id=self._id,
                transport=self._transport,
                stage=self._stage,
                outcome=outcome,
                usage=self._usage,
                spend_status="unknown",
            )


@contextmanager
def provider_attempt(transport: str) -> Iterator[Attempt]:
    attempt = Attempt(current_evidence(), transport)
    try:
        yield attempt
    except BaseException:
        attempt.finish("failed_or_cancelled")
        raise
    else:
        attempt.finish("returned")


class ExecutionEvidenceMiddleware:
    """Bind observations to a server-generated request ID when enabled."""

    def __init__(self, app: Any, *, sink: EvidenceSink) -> None:
        self.app = app
        self.sink = sink

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if (
            scope.get("type") != "http"
            or scope.get("method") != "POST"
            or scope.get("path", "").rstrip("/") != "/api/v1/copilot/investigations"
        ):
            await self.app(scope, receive, send)
            return
        with request_evidence(self.sink) as evidence:
            async def send_with_id(message: Any) -> None:
                if message["type"] == "http.response.start":
                    message.setdefault("headers", []).append(
                        (b"x-aiops-execution-id", evidence.request_id.encode("ascii"))
                    )
                await send(message)

            await self.app(scope, receive, send_with_id)
