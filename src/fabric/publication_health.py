"""Offline inspection of semantic structure and saved dataset status evidence."""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .medallion_health import FreshnessSloConfig, dataset_status
from .semantic_definition_validator import inspect_semantic_model_definition

_MAX_BYTES = 5 * 1024 * 1024
_PRECEDENCE = ("unavailable", "failed", "stale", "degraded", "unknown", "healthy")


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else None


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _table_status(
    table: str,
    rows: list[Mapping[str, Any]],
    count: int | None,
    config: FreshnessSloConfig,
    now: datetime,
) -> dict[str, Any]:
    applicable = [
        row
        for row in rows
        if (row.get("source_family") or row.get("table_name")) == table
    ]
    latest: dict[str, tuple[datetime, list[dict[str, Any]]]] = {}
    reasons = set()
    threshold = config.slo_seconds(table)
    if not math.isfinite(threshold) or threshold <= 0:
        raise ValueError("invalid_freshness_slo")
    for row in applicable:
        stamp = _timestamp(
            row.get("ingested_at") or row.get("observed_at") or row.get("timestamp")
        )
        observed = (
            _timestamp(row.get("observed_at")) if row.get("observed_at") else stamp
        )
        if stamp is None or observed is None or stamp > now or observed > now:
            reasons.add("invalid_or_future_timestamp")
            continue
        scope = row.get("requested_scope", {})
        if "requested_scope_json" in row and "requested_scope" not in row:
            try:
                scope = json.loads(row["requested_scope_json"])
            except (TypeError, ValueError):
                reasons.add("invalid_scope")
                continue
        if not isinstance(scope, Mapping) or any(
            not isinstance(key, str)
            or not isinstance(values, list)
            or any(not isinstance(value, str) for value in values)
            for key, values in scope.items()
        ):
            reasons.add("invalid_scope")
            continue
        scope = {key: sorted(set(values)) for key, values in scope.items()}
        scope_key = json.dumps(scope, sort_keys=True)
        normalized = dict(row)
        normalized["requested_scope"] = dict(scope)
        normalized.pop("requested_scope_json", None)
        normalized["ingested_at"] = stamp.isoformat()
        normalized["observed_at"] = observed.isoformat()
        previous = latest.get(scope_key)
        if previous is None or stamp > previous[0]:
            latest[scope_key] = (stamp, [normalized])
        elif stamp == previous[0]:
            previous[1].append(normalized)
    scoped_counts: list[int | None] = []
    for _, scope_rows in latest.values():
        if any(row != scope_rows[0] for row in scope_rows[1:]):
            reasons.add("conflicting_latest_status")
        first_count = scope_rows[0].get("row_count")
        scoped_counts.append(
            first_count
            if _count(first_count)
            and all(
                _count(row.get("row_count")) and row["row_count"] == first_count
                for row in scope_rows
            )
            else None
        )
    states = []
    freshness = []
    qualities = []
    for row in (row for _, scope_rows in latest.values() for row in scope_rows):
        if row.get("status") not in {"succeeded", "failed"}:
            reasons.add("attempt_status_unknown")
        if row.get("quality") not in {"complete", "degraded"}:
            reasons.add("quality_unknown")
        if row.get("availability") not in {
            "available",
            "healthy",
            "healthy-empty",
            "unavailable",
            "failed",
            "stale",
            "degraded",
        }:
            reasons.add("availability_unknown")
        if count is None and not _count(row.get("row_count")):
            reasons.add("row_count_unknown")
        result = dataset_status(
            table,
            source_status=[row],
            row_count=(
                count
                if count is not None
                else (row["row_count"] if _count(row.get("row_count")) else 0)
            ),
            freshness_slo=config,
            clock=lambda: now,
        )
        state = result["availability"]
        observed = _timestamp(row["observed_at"])
        if observed is not None and (now - observed).total_seconds() > threshold:
            state = "stale" if state not in {"unavailable", "failed"} else state
        declared = row.get("availability")
        if declared in {"unavailable", "failed", "stale", "degraded"}:
            state = min(
                (state, declared),
                key=lambda value: _PRECEDENCE.index(
                    "healthy" if value == "healthy-empty" else value
                ),
            )
        states.append("healthy" if state == "healthy-empty" else state)
        freshness.append(
            "stale"
            if observed and (now - observed).total_seconds() > threshold
            else "fresh"
        )
        qualities.append(result["quality"])
    if not applicable:
        reasons.add("source_status_missing")
    if not latest:
        states.append("unknown")
    if reasons:
        states.append("unknown")
    state = min(states, key=_PRECEDENCE.index)
    total = count
    if total is None and scoped_counts and all(
        value is not None for value in scoped_counts
    ):
        total = sum(value for value in scoped_counts if value is not None)
    return {
        "table_name": table,
        "availability": "healthy-empty" if state == "healthy" and total == 0 else state,
        "freshness": "unknown"
        if not freshness
        else ("stale" if "stale" in freshness else "fresh"),
        "quality": (
            "degraded"
            if "degraded" in qualities
            else "complete"
            if qualities and set(qualities) == {"complete"}
            else "unknown"
        ),
        "row_count": total,
        "observed_scope_count": len(latest),
        "reason_codes": sorted(reasons),
    }


def check_publication_health(
    *,
    definition: object,
    expected_tables: Sequence[str],
    source_status: Sequence[Mapping[str, Any]],
    row_counts: Mapping[str, int] | None = None,
    expected_ontology_generation: str | None = None,
    freshness_slo: FreshnessSloConfig | None = None,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Inspect snapshots, optionally requiring an exact version:generation binding.

    The binding compares the saved semantic annotation only, never native
    ontology state, source provenance or live publication.
    """
    if expected_ontology_generation is not None and (
        not isinstance(expected_ontology_generation, str)
        or expected_ontology_generation != expected_ontology_generation.strip()
        or len(expected_ontology_generation.split(":")) != 2
        or any(
            not part.strip()
            for part in expected_ontology_generation.split(":")
        )
    ):
        raise ValueError("invalid_expected_ontology_generation")
    if (
        not isinstance(expected_tables, (list, tuple))
        or not 1 <= len(expected_tables) <= 200
        or any(not isinstance(t, str) or not t.strip() for t in expected_tables)
        or len({t.casefold() for t in expected_tables}) != len(expected_tables)
    ):
        raise ValueError("invalid_expected_tables")
    if (
        not isinstance(source_status, (list, tuple))
        or len(source_status) > 10_000
        or any(not isinstance(row, Mapping) for row in source_status)
    ):
        raise ValueError("invalid_source_status")
    row_counts = {} if row_counts is None else row_counts
    if not isinstance(row_counts, Mapping) or any(
        table not in expected_tables or not _count(count)
        for table, count in row_counts.items()
    ):
        raise ValueError("invalid_row_counts")
    now = (clock or (lambda: datetime.now(UTC)))()
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError("timezone_aware_clock_required")
    now = now.astimezone(UTC)
    validation, parts = inspect_semantic_model_definition(definition)
    model = parts.get("model.bim", {}).get("model", {})
    model = model if isinstance(model, dict) else {}
    tables = model.get("tables", [])
    names = (
        {
            table["name"]
            for table in tables
            if isinstance(table, dict) and isinstance(table.get("name"), str)
        }
        if isinstance(tables, list)
        else set()
    )
    reasons = [] if names == set(expected_tables) else ["semantic_table_set_mismatch"]
    binding_status = "not-checked"
    if expected_ontology_generation is not None:
        annotations = model.get("annotations", [])
        bindings = (
            [
                entry.get("value")
                for entry in annotations
                if isinstance(entry, Mapping)
                and entry.get("name") == "aiops.ontologyGeneration"
            ]
            if isinstance(annotations, list)
            else []
        )
        if len(bindings) == 1 and bindings[0] == expected_ontology_generation:
            binding_status = "matched-snapshot"
        else:
            binding_status = "blocked"
            reasons.append(
                "ontology_generation_missing"
                if not bindings
                else "ontology_generation_ambiguous"
                if len(bindings) > 1
                else "ontology_generation_mismatch"
            )
    reports = [
        _table_status(
            table,
            list(source_status),
            row_counts.get(table),
            freshness_slo or FreshnessSloConfig(),
            now,
        )
        for table in sorted(expected_tables)
    ]
    states = [
        "healthy"
        if report["availability"] == "healthy-empty"
        else report["availability"]
        for report in reports
    ]
    overall = (
        "deployment-blocked"
        if not validation["valid"] or reasons
        else min(states, key=_PRECEDENCE.index)
    )
    return {
        "schema_version": "1.0.0",
        "evidence_mode": "offline-snapshot",
        "as_of": now.isoformat(),
        "scope_coverage": "not-verified",
        "native_publication": "not-checked",
        "ontology_generation_binding": binding_status,
        "live_binding_and_queryability": "not-checked",
        "definition_validation": validation,
        "tables": reports,
        "overall_status": overall,
        "reason_codes": reasons,
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Print a bounded offline report; exit 0 healthy, 1 findings, 2 bad input."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--as-of")
    args = parser.parse_args(argv)
    try:
        with args.input.open("rb") as source:
            raw = source.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("input_too_large")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise TypeError("invalid_input")
        now = _timestamp(args.as_of) if args.as_of is not None else datetime.now(UTC)
        if now is None:
            raise ValueError("invalid_as_of")
        report = check_publication_health(
            definition=payload["definition"],
            expected_tables=payload["expected_tables"],
            source_status=payload["source_status"],
            row_counts=payload.get("row_counts"),
            expected_ontology_generation=payload.get("expected_ontology_generation"),
            clock=lambda: now,
        )
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        print(
            json.dumps(
                {"status": "invalid-input", "reason_code": "invalid_snapshot_input"}
            )
        )
        return 2
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 0 if report["overall_status"] == "healthy" else 1


if __name__ == "__main__":
    raise SystemExit(main())
