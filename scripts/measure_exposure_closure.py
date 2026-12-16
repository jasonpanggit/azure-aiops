#!/usr/bin/env python3
"""Read-only measurement of Exposure current keys, ages and source closure.

Never writes to Fabric, OneLake or any other store, and prints aggregate counts
only (no resource, tenant or subscription ids, no payloads).

Mode A (default) reads ``silver_exposure_observations`` and reports current-key
counts, open keys by evidence family, age buckets of the last write and how many
keys are resolved. Mode B (``--with-source``) also fetches the Defender
sub-assessments read-only from Azure Resource Graph and reports, per connection
label, how many open keys the source reports healthy (closable by plan 17) and
how many are absent from the fetch (candidates for plan 18, not acted on).

Run with ``PYTHONPATH=src`` (or ``uv run`` from an installed checkout).

Exit codes: 0 ok, 1 a ``--min-resolved`` / ``--resolved-equals`` check failed,
2 a read or parse failure.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from fabric_pipelines.exposure_history_slim import _replay_observation
from intelligence.vulnerability.observations import current_key_for, evidence_family
from intelligence.vulnerability.projector import project_current

OBSERVATION_COLUMNS = (
    "observation_id",
    "current_key",
    "event",
    "event_time",
    "operation_succeeded",
    "source_sequence",
    "source_generation",
    "ingested_at",
    "source_family",
    "connection_id",
    "tenant_id",
    "target_id",
    "target_kind",
    "weakness_id",
    "weakness_kind",
)
DEFAULT_CUTOFF = "2026-12-15"
STORAGE_RESOURCE = "https://storage.azure.com"
TABLE_URI_ENV = "AIOPS_EXPOSURE_OBSERVATIONS_URI"
OPEN_KEYS_SCOPE = "@open-keys"
INACTIVE_STATUSES = frozenset({"healthy", "notapplicable", "not applicable", "resolved"})


class MeasurementError(Exception):
    """A read or parse failure; maps to exit code 2."""


def _parse_time(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _subscription_of(target_id: str) -> str:
    parts = str(target_id or "").casefold().split("/")
    return parts[2] if len(parts) > 2 and parts[1] == "subscriptions" else ""


class ClosureFold:
    """Per-key fold of observation rows into counts; holds no payloads."""

    def __init__(self) -> None:
        self._rows: dict[str, list[tuple]] = {}
        self._last_written: dict[str, datetime] = {}
        self.observation_rows = 0

    def add(self, row: Mapping[str, Any]) -> None:
        try:
            key = str(row["current_key"])
            ingested = str(row["ingested_at"] or "")
            family = evidence_family(str(row["source_family"]))
            replay = (
                str(row["observation_id"]),
                str(row["event"]),
                row.get("event_time"),
                row.get("operation_succeeded"),
                str(row.get("source_sequence") or ""),
                str(row.get("source_generation") or ""),
                ingested,
                str(row["source_family"]),
                family,
                str(row.get("connection_id") or ""),
                (
                    str(row.get("tenant_id") or ""),
                    str(row.get("target_id") or ""),
                    str(row.get("target_kind") or ""),
                    str(row.get("weakness_id") or ""),
                    str(row.get("weakness_kind") or ""),
                ),
            )
        except KeyError as exc:
            raise MeasurementError(f"observation row missing column {exc}") from exc
        self._rows.setdefault(key, []).append(replay)
        written = _parse_time(ingested)
        if written is not None and (
            key not in self._last_written or written > self._last_written[key]
        ):
            self._last_written[key] = written
        self.observation_rows += 1

    def add_batches(self, batches: Iterable[Iterable[Mapping[str, Any]]]) -> None:
        for batch in batches:
            for row in batch:
                self.add(row)

    def report(
        self, *, now: datetime, cutoff: datetime
    ) -> tuple[dict[str, Any], dict[str, tuple[str, str]]]:
        """Return the aggregate report and the open Defender CVE keys.

        The second value maps ``current_key`` to ``(subscription, tenant)`` for
        keys whose Defender family is active; it feeds Mode B and is never
        printed.
        """
        states: Counter[str] = Counter()
        open_by_family: Counter[str] = Counter()
        open_by_kind: Counter[str] = Counter()
        ages: Counter[str] = Counter()
        open_defender: dict[str, tuple[str, str]] = {}
        for key, rows in self._rows.items():
            current = project_current(
                tuple(_replay_observation(key, row) for row in rows)  # type: ignore[arg-type]
            )
            states[current.state] += 1
            for family in current.active_source_families:
                open_by_family[family] += 1
            if current.active:
                open_by_kind[rows[0][10][2]] += 1
            if "defender" in current.active_source_families:
                tenant, target, kind, _, weakness_kind = rows[0][10]
                if kind == "server" and weakness_kind == "cve":
                    open_defender[key] = (_subscription_of(target), tenant)
            written = self._last_written.get(key)
            if written is None:
                ages["unknown"] += 1
                continue
            age_days = (now - written).total_seconds() / 86400
            ages["lt_1d" if age_days < 1 else "1_to_7d" if age_days <= 7 else "gt_7d"] += 1
            if written < cutoff:
                ages["written_before_cutoff"] += 1
        report = {
            "observation_rows": self.observation_rows,
            "current_keys": len(self._rows),
            "keys_by_state": dict(sorted(states.items())),
            "open_keys": states["missing"] + states["reintroduced"],
            "open_keys_by_source_family": dict(sorted(open_by_family.items())),
            "open_keys_by_target_kind": dict(sorted(open_by_kind.items())),
            "open_defender_server_cve_keys": len(open_defender),
            "resolved_keys": states["resolved"],
            "keys_by_last_write_age": {
                bucket: ages[bucket]
                for bucket in (
                    "lt_1d",
                    "1_to_7d",
                    "gt_7d",
                    "written_before_cutoff",
                    "unknown",
                )
            },
            "cutoff": cutoff.date().isoformat(),
        }
        return report, open_defender


def source_closure_counts(
    rows: Sequence[Mapping[str, Any]],
    open_defender: Mapping[str, tuple[str, str]],
    subscriptions: Iterable[str],
) -> dict[str, Any]:
    """Compare fetched sub-assessments with the open Defender keys of a scope."""
    from onboarding.defender_normalize import (
        normalize_vulnerability_resolutions,
        normalize_vulnerability_subassessments,
    )

    scope = {value.strip().casefold() for value in subscriptions}
    active: set[str] = set()
    inactive: set[str] = set()
    inactive_rows = 0
    for row in rows:
        properties = row.get("properties") if isinstance(row.get("properties"), Mapping) else {}
        status = properties.get("status")
        code = status.get("code") if isinstance(status, Mapping) else status
        if str(code or "").casefold() in INACTIVE_STATUSES:
            inactive_rows += 1
        for target, names in (
            (active, normalize_vulnerability_subassessments(row, "")),
            (inactive, normalize_vulnerability_resolutions(row, "")),
        ):
            for entity in names:
                target.add(
                    current_key_for(
                        tenant_id=str(entity.get("tenantId") or ""),
                        target_id=str(entity["targetResourceId"]),
                        target_kind="server",
                        weakness_kind="cve",
                        weakness_id=str(entity["cveId"]),
                    )
                )
    in_scope = {
        key for key, (subscription, _) in open_defender.items() if subscription in scope
    }
    return {
        "fetched_rows": len(rows),
        "inactive_rows": inactive_rows,
        "open_keys_in_scope": len(in_scope),
        "open_keys_closable_by_inactive_row": len((in_scope & inactive) - active),
        "open_keys_reported_active": len(in_scope & active),
        "open_keys_absent_from_fetch": len(in_scope - active - inactive),
    }


def _storage_token() -> str:
    try:
        result = subprocess.run(
            [
                "az",
                "account",
                "get-access-token",
                "--resource",
                STORAGE_RESOURCE,
                "--query",
                "accessToken",
                "--output",
                "tsv",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise MeasurementError("could not obtain a storage token") from exc
    token = result.stdout.strip()
    if not token:
        raise MeasurementError("empty storage token")
    return token


def read_observation_batches(table_uri: str, *, batch_size: int = 50_000):
    """Stream observation columns from the Delta table; read-only."""
    try:
        from deltalake import DeltaTable

        table = DeltaTable(
            table_uri,
            storage_options={
                "bearer_token": _storage_token(),
                "use_fabric_endpoint": "true",
            },
        )
        dataset = table.to_pyarrow_dataset()
        for batch in dataset.to_batches(
            columns=list(OBSERVATION_COLUMNS), batch_size=batch_size
        ):
            yield batch.to_pylist()
    except MeasurementError:
        raise
    except Exception as exc:
        raise MeasurementError(f"observation table unreadable: {type(exc).__name__}") from exc


def fetch_defender_subassessments(
    subscriptions: Sequence[str],
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch sub-assessments read-only from ARG; returns rows and completeness."""
    from onboarding.azure_clients import AzureCliArgClient
    from onboarding.query_catalog import QueryCatalog

    spec = next(
        item for item in QueryCatalog().build(None) if item.name == "defender_subassessments"
    )
    try:
        result = AzureCliArgClient(page_size=1000, max_pages=1000, timeout=300).query_with_metadata(
            spec, list(subscriptions)
        )
    except Exception as exc:
        raise MeasurementError(f"sub-assessment fetch failed: {type(exc).__name__}") from exc
    return [dict(row) for row in result.rows], bool(result.complete)


def _parse_connections(values: Sequence[str]) -> dict[str, list[str]]:
    connections: dict[str, list[str]] = {}
    for value in values:
        label, separator, subscriptions = value.partition("=")
        ids = [item for item in subscriptions.split(",") if item.strip()]
        if not separator or not label.strip() or not ids:
            raise MeasurementError("--connection must be LABEL=subscription[,subscription...]")
        connections[label.strip()] = ids
    return connections


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--table-uri", default=os.environ.get(TABLE_URI_ENV, ""))
    parser.add_argument("--json", action="store_true", help="print one JSON object to stdout")
    parser.add_argument("--cutoff", default=DEFAULT_CUTOFF, help="YYYY-MM-DD last-write cutoff")
    parser.add_argument("--min-resolved", type=int)
    parser.add_argument("--resolved-equals", type=int)
    parser.add_argument("--with-source", action="store_true")
    parser.add_argument(
        "--connection",
        action="append",
        default=[],
        help=(
            "LABEL=sub1,sub2 (repeatable; Mode B), or LABEL=@open-keys to use the "
            "subscriptions of the open Defender keys. Labels are echoed, ids never are."
        ),
    )
    return parser


def run(argv: Sequence[str] | None = None, *, batches=None, fetch=None, now=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cutoff = _parse_time(args.cutoff)
        if cutoff is None:
            raise MeasurementError("invalid --cutoff")
        if batches is None:
            if not args.table_uri:
                raise MeasurementError(f"--table-uri or {TABLE_URI_ENV} is required")
            batches = read_observation_batches(args.table_uri)
        fold = ClosureFold()
        fold.add_batches(batches)
        report, open_defender = fold.report(now=now or datetime.now(UTC), cutoff=cutoff)
        if args.with_source:
            connections = _parse_connections(args.connection)
            if not connections:
                raise MeasurementError("--with-source needs at least one --connection")
            fetcher = fetch or fetch_defender_subassessments
            report["source"] = {}
            for label, subscriptions in sorted(connections.items()):
                if subscriptions == [OPEN_KEYS_SCOPE]:
                    subscriptions = sorted(
                        {sub for sub, _ in open_defender.values() if sub}
                    )
                rows, complete = fetcher(subscriptions)
                counts = source_closure_counts(rows, open_defender, subscriptions)
                report["source"][label] = {
                    **counts,
                    "scope_subscriptions": len(subscriptions),
                    "fetch_complete": complete,
                }
    except MeasurementError as exc:
        print(f"measure_exposure_closure: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - malformed rows are a parse failure
        print(f"measure_exposure_closure: unreadable data: {type(exc).__name__}", file=sys.stderr)
        return 2
    rendered = json.dumps(report, indent=2, sort_keys=True)
    if args.json:
        print(json.dumps(report, sort_keys=True))
        print(rendered, file=sys.stderr)
    else:
        print(rendered)
    resolved = report["resolved_keys"]
    if args.min_resolved is not None and resolved < args.min_resolved:
        print(f"resolved keys {resolved} < required {args.min_resolved}", file=sys.stderr)
        return 1
    if args.resolved_equals is not None and resolved != args.resolved_equals:
        print(f"resolved keys {resolved} != expected {args.resolved_equals}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run())
