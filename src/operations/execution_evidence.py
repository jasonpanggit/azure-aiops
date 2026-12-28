"""Opt-in, privacy-bounded execution observations; never a release receipt."""

from __future__ import annotations

import contextvars
import logging
import queue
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
_MAX_EVENTS_PER_REQUEST = 512


def _valid_fields(kind: str, fields: dict[str, Any]) -> bool:
    if kind in {"request_started", "request_finished", "worker_started", "worker_finished"}:
        return not fields
    if kind == "branch":
        return fields == {"branch": "canonical_service_entered"}
    if kind == "planner_decision":
        return (
            set(fields) == {"source", "decision"}
            and fields["source"] in ("foundry", "other")
            and fields["decision"] in ("accepted", "fallback")
        )
    if kind == "observations_finished":
        return (
            set(fields) == {"canonical_entered", "coverage_complete", "spend_status", "decision"}
            and type(fields["canonical_entered"]) is bool
            and fields["coverage_complete"] is False
            and fields["spend_status"] == "unknown"
            and fields["decision"] == "HOLD"
        )
    if kind in {"attempt_started", "attempt_finished"}:
        expected = {"attempt_id", "transport", "stage"}
        if kind == "attempt_finished":
            expected |= {"outcome", "usage", "spend_status"}
        if set(fields) != expected:
            return False
        attempt_id = fields["attempt_id"]
        if (
            type(attempt_id) is not str
            or len(attempt_id) != 32
            or any(c not in "0123456789abcdef" for c in attempt_id)
            or fields["transport"] not in ("rest", "sdk")
            or fields["stage"] not in ("planner", "narrator", "other")
        ):
            return False
        if kind == "attempt_finished":
            usage = fields["usage"]
            return (
                fields["outcome"] in ("returned", "failed_or_cancelled")
                and fields["spend_status"] == "unknown"
                and type(usage) is dict
                and set(usage) <= {"input_tokens", "output_tokens", "total_tokens"}
                and all(type(value) is int and 0 <= value <= 1_000_000_000 for value in usage.values())
            )
        return True
    return False


class _EvidenceDispatcher:
    """Isolate optional callbacks behind one bounded process-wide queue.

    A blocked sink stalls this dispatcher, so sinks must still be non-blocking.
    Later queue loss suppresses the affected request's terminal observation.
    """

    def __init__(self, capacity: int = 1024) -> None:
        self._queue: queue.Queue[tuple[RequestEvidence, dict[str, Any]]] = queue.Queue(capacity)
        self._start_lock = threading.Lock()
        self._started = False

    def submit(self, evidence: RequestEvidence, event: dict[str, Any]) -> bool:
        with self._start_lock:
            if not self._started:
                try:
                    threading.Thread(target=self._run, daemon=True, name="execution-evidence").start()
                except Exception:  # noqa: BLE001 - optional dispatcher startup must fail closed
                    return False
                self._started = True
        try:
            self._queue.put_nowait((evidence, event))
        except queue.Full:
            return False
        return True

    def _run(self) -> None:
        while True:
            evidence, event = self._queue.get()
            try:
                with evidence._lock:
                    failed = evidence._failed
                if not failed:
                    try:
                        evidence._sink(event)
                    except BaseException:  # noqa: BLE001 - optional callbacks cannot stop dispatch
                        evidence._fail()
                        try:
                            _LOGGER.warning("Execution evidence sink failed; observations are incomplete")
                        except BaseException:  # noqa: BLE001, S112 - logging is also optional
                            continue
            finally:
                self._queue.task_done()


_DISPATCHER = _EvidenceDispatcher()


class RequestEvidence:
    """Emit bounded observations asynchronously to a protected internal sink.

    A missing terminal observation means incomplete evidence. Late events are
    discarded; even a delivered terminal is always HOLD, not completeness proof.
    """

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
            try:
                valid = _valid_fields(kind, fields)
            except Exception:  # noqa: BLE001 - invalid observations must not affect the request
                valid = False
            if not valid:
                self._failed = True
                return
            if self._closed and kind != "observations_finished":
                self._failed = True
                return
            if self._sequence >= _MAX_EVENTS_PER_REQUEST:
                self._failed = True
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
                submitted = _DISPATCHER.submit(self, event)
            except Exception:  # noqa: BLE001 - optional dispatch must not affect the request
                submitted = False
            if not submitted:
                self._failed = True

    def _fail(self) -> None:
        with self._lock:
            self._failed = True

    @property
    def failed(self) -> bool:
        """Report callback or event loss to an in-process observer."""
        with self._lock:
            return self._failed

    def branch(self, branch: str) -> None:
        if branch != "canonical_service_entered":
            self._fail()
            return
        with self._lock:
            self._canonical_entered = True
            self._emit("branch", branch=branch)

    def decision(self, source: str, decision: str) -> None:
        if source not in ("foundry", "other") or decision not in ("accepted", "fallback"):
            self._fail()
            return
        self._emit("planner_decision", source=source, decision=decision)

    def begin_worker(self) -> None:
        with self._lock:
            if self._closed or self._workers >= _MAX_EVENTS_PER_REQUEST:
                self._failed = True
                return
            self._workers += 1
            self._emit("worker_started")

    def end_worker(self) -> None:
        with self._lock:
            if not self._workers:
                self._failed = True
                return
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
    evidence = current_evidence()
    if evidence is None:
        yield
        return
    if name not in ("planner", "narrator"):
        evidence._fail()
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
        if evidence is not None and transport not in ("rest", "sdk"):
            evidence._fail()
        elif evidence is not None:
            evidence._emit(
                "attempt_started", attempt_id=self._id, transport=transport, stage=self._stage
            )

    def observe(self, response: Any) -> None:
        if self._evidence is None or self._transport != "rest" or not isinstance(response, Mapping):
            return
        try:
            usage = response.get("usage")
            if not isinstance(usage, Mapping):
                return
            for key in ("input_tokens", "output_tokens", "total_tokens"):
                value = usage.get(key)
                if type(value) is int and 0 <= value <= 1_000_000_000:
                    self._usage[key] = value
        except Exception:  # noqa: BLE001 - optional observations must not affect the response
            self._evidence._fail()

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
