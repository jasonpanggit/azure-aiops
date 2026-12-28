"""Opt-in console diagnostics; these observations never authorize release."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from operations.execution_evidence import _MAX_EVENTS_PER_REQUEST, _valid_fields

CONSOLE_PREFIX = "aiops_execution_evidence_v1 "
_HEX_ID = re.compile(r"^[0-9a-f]{32}$")
_APP_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_REVISION = re.compile(r"^[a-z0-9][a-z0-9-]{0,127}$")
_MAX_LINE_BYTES = 2048


class DiagnosticLogs(Protocol):
    def query_execution_diagnostic(
        self, workspace_id: str, app_name: str, request_id: str
    ) -> list[dict[str, Any]]: ...


def _valid_event(event: Any) -> bool:
    if type(event) is not dict:
        return False
    common = {"schema_version", "request_id", "sequence", "kind"}
    if not common <= set(event):
        return False
    if (
        type(event["schema_version"]) is not int
        or event["schema_version"] != 1
        or type(event["request_id"]) is not str
        or not _HEX_ID.fullmatch(event["request_id"])
        or type(event["sequence"]) is not int
        or not 1 <= event["sequence"] <= _MAX_EVENTS_PER_REQUEST
        or type(event["kind"]) is not str
    ):
        return False
    fields = {key: value for key, value in event.items() if key not in common}
    try:
        return _valid_fields(event["kind"], fields)
    except Exception:  # noqa: BLE001 - malformed external observations fail closed
        return False


def console_sink(write_line: Callable[[str], None] | None = None) -> Callable[[Mapping[str, Any]], None]:
    """Create an explicit opt-in sink; the caller must protect console access."""
    if write_line is None:
        def write_line(line: str) -> None:
            print(line, file=sys.stdout, flush=True)

    def emit(event: Mapping[str, Any]) -> None:
        if not _valid_event(event):
            raise ValueError("Invalid execution observation")
        line = CONSOLE_PREFIX + json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        if len(line.encode("ascii")) > _MAX_LINE_BYTES:
            raise ValueError("Execution observation exceeds the diagnostic limit")
        write_line(line)

    return emit


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate diagnostic field")
        result[key] = value
    return result


def _hold(reason: str, *, observed: bool = False, canonical: bool = False) -> dict[str, Any]:
    return {
        "decision": "HOLD",
        "diagnostic_status": "self_reported_observed" if observed else "incomplete",
        "reason": reason,
        "canonical_branch_observed": canonical,
        "spend_status": "unknown",
        "release_credit": False,
    }


def join_execution_diagnostic(
    rows: list[dict[str, Any]], *, app_name: str, revision: str, request_id: str
) -> dict[str, Any]:
    """Join bounded console rows only as self-reported, non-release diagnostics."""
    if (
        type(app_name) is not str
        or not _APP_NAME.fullmatch(app_name)
        or type(revision) is not str
        or not _REVISION.fullmatch(revision)
        or type(request_id) is not str
        or not _HEX_ID.fullmatch(request_id)
    ):
        return _hold("invalid_selector")
    if type(rows) is not list or not rows or len(rows) > _MAX_EVENTS_PER_REQUEST:
        return _hold("missing_or_excess_rows")
    events: list[dict[str, Any]] = []
    location: tuple[str, str, str] | None = None
    for row in rows:
        if type(row) is not dict or set(row) != {"app", "revision", "replica", "container", "line"}:
            return _hold("invalid_row")
        if row["app"] != app_name or row["revision"] != revision:
            return _hold("wrong_platform_identity")
        if any(type(row[key]) is not str or not row[key] or len(row[key]) > 256
               for key in ("replica", "container")):
            return _hold("invalid_platform_identity")
        current_location = (row["revision"], row["replica"], row["container"])
        if location is not None and location != current_location:
            return _hold("mixed_platform_identity")
        location = current_location
        line = row["line"]
        if (
            type(line) is not str
            or len(line) > _MAX_LINE_BYTES
            or not line.isascii()
            or not line.startswith(CONSOLE_PREFIX)
        ):
            return _hold("invalid_line")
        try:
            event = json.loads(line[len(CONSOLE_PREFIX):], object_pairs_hook=_object_without_duplicates)
        except (ValueError, RecursionError):
            return _hold("invalid_line")
        if not _valid_event(event) or event["request_id"] != request_id:
            return _hold("invalid_event")
        events.append(event)

    events.sort(key=lambda event: event["sequence"])
    if [event["sequence"] for event in events] != list(range(1, len(events) + 1)):
        return _hold("missing_or_duplicate_sequence")
    kinds = [event["kind"] for event in events]
    if (
        kinds[0] != "request_started"
        or kinds[-1] != "observations_finished"
        or kinds.count("request_started") != 1
        or kinds.count("request_finished") != 1
        or kinds.count("observations_finished") != 1
    ):
        return _hold("incomplete_lifecycle")
    workers = 0
    attempts: dict[str, tuple[str, str]] = {}
    seen_attempts: set[str] = set()
    canonical = False
    for event in events:
        kind = event["kind"]
        if kind == "worker_started":
            workers += 1
        elif kind == "worker_finished":
            workers -= 1
            if workers < 0:
                return _hold("invalid_lifecycle")
        elif kind == "branch":
            canonical = True
        elif kind == "attempt_started":
            attempt_id = event["attempt_id"]
            if attempt_id in seen_attempts:
                return _hold("invalid_lifecycle")
            seen_attempts.add(attempt_id)
            attempts[attempt_id] = (event["transport"], event["stage"])
        elif kind == "attempt_finished":
            attempt_id = event["attempt_id"]
            if attempts.pop(attempt_id, None) != (event["transport"], event["stage"]):
                return _hold("invalid_lifecycle")
    if workers or attempts or events[-1]["canonical_entered"] is not canonical:
        return _hold("incomplete_lifecycle")
    return _hold("self_reported_only", observed=True, canonical=canonical)


def read_execution_diagnostic(
    client: DiagnosticLogs, workspace_id: str, *, app_name: str, revision: str, request_id: str
) -> dict[str, Any]:
    """Explicitly query and join diagnostics; failures never produce release credit."""
    if (
        type(app_name) is not str
        or not _APP_NAME.fullmatch(app_name)
        or type(revision) is not str
        or not _REVISION.fullmatch(revision)
        or type(request_id) is not str
        or not _HEX_ID.fullmatch(request_id)
    ):
        return _hold("invalid_selector")
    try:
        rows = client.query_execution_diagnostic(workspace_id, app_name, request_id)
    except Exception:  # noqa: BLE001 - read failures are sanitized, incomplete diagnostics
        return _hold("query_unavailable")
    return join_execution_diagnostic(rows, app_name=app_name, revision=revision, request_id=request_id)
