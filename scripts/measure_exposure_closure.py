#!/usr/bin/env python3
"""Read-only measurement of Exposure current keys, ages and source closure.

Never writes to Fabric, OneLake, Azure or any other store, and prints aggregate
counts only (no resource, tenant, subscription or connection ids, no payloads;
subscriptions appear as ordinals s1, s2, ...).

Mode A (default) reads ``silver_exposure_observations`` and reports current-key
counts, open keys by evidence family and target kind, age buckets of the last
write and how many keys are resolved.

Mode B (``--with-source``) also fetches the Defender container-image assessments
read-only from Azure Resource Graph and classifies every open image key: closable
by an inactive source row, still reported active, held (an unparsed active row
may name any CVE), CVE absent on a still-present digest, digest absent from the
fetch, or scope unmapped. The two absent classes are only reported; they are
candidates for the per-run diff, never acted on here.

Run with ``PYTHONPATH=src`` (or ``uv run`` from an installed checkout).

Exit codes: 0 ok, 1 an assertion flag failed, 2 a read or parse failure.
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
from intelligence.vulnerability.observations import evidence_family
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
LEGACY_CONNECTION_PREFIX = "legacy:"
IMAGE_KIND = "container_image"
IMAGE_CLASSES = (
    "closable_by_inactive_row",
    "still_reported_active",
    "held_digest_unparsed",
    "cve_absent_candidates",
    "digest_absent_candidates",
    "scope_unmapped",
)

# (subscription decoded from the connection id, digest, CVE) of one open image key
ImageKey = tuple[str, str, str]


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


def _subscription_of_connection(connection_id: str) -> str:
    text = str(connection_id or "").strip().casefold()
    if not text.startswith(LEGACY_CONNECTION_PREFIX):
        return ""
    subscription = text[len(LEGACY_CONNECTION_PREFIX):]
    return "" if subscription == "unknown" else subscription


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
    ) -> tuple[dict[str, Any], list[ImageKey]]:
        """Return the aggregate report and the open Defender image keys.

        The second value feeds Mode B and is never printed.
        """
        states: Counter[str] = Counter()
        open_by_family: Counter[str] = Counter()
        open_by_kind: Counter[str] = Counter()
        ages: Counter[str] = Counter()
        open_images: list[ImageKey] = []
        for key, rows in self._rows.items():
            current = project_current(
                tuple(_replay_observation(key, row) for row in rows)  # type: ignore[arg-type]
            )
            states[current.state] += 1
            for family in current.active_source_families:
                open_by_family[family] += 1
            _, target, kind, weakness, weakness_kind = rows[0][10]
            if current.active:
                open_by_kind[kind] += 1
                if (
                    "defender" in current.active_source_families
                    and kind == IMAGE_KIND
                    and weakness_kind == "cve"
                ):
                    open_images.append(
                        (
                            _subscription_of_connection(rows[0][9]),
                            target.strip().casefold(),
                            weakness.strip().upper(),
                        )
                    )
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
            "open_image_keys": len(open_images),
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
        return report, open_images


def image_closure_counts(
    rows: Sequence[Mapping[str, Any]],
    open_images: Sequence[ImageKey],
    *,
    fetch_complete: bool,
    provider_verified: bool = False,
) -> dict[str, Any]:
    """Classify open image keys against the fetched image assessments.

    Rows are bucketed by their own subscription so each open key is compared with
    the evidence of the subscription its connection id names. Subscriptions are
    reported as ordinals (s1, s2, ...) assigned in sorted order, never as ids.
    """
    from onboarding.defender_normalize import (
        analyze_container_image_rows,
        is_container_image_assessment,
    )

    by_subscription: dict[str, list[Mapping[str, Any]]] = {}
    inactive_rows = 0
    image_rows = 0
    for row in rows:
        if not is_container_image_assessment(row):
            continue
        image_rows += 1
        by_subscription.setdefault(
            str(row.get("subscriptionId") or "").strip().casefold(), []
        ).append(row)
    analyses = {
        subscription: analyze_container_image_rows(group, "")
        for subscription, group in by_subscription.items()
    }
    for group in by_subscription.values():
        for row in group:
            properties = row.get("properties")
            status = properties.get("status") if isinstance(properties, Mapping) else None
            code = status.get("code") if isinstance(status, Mapping) else status
            if str(code or "").casefold() in {
                "healthy",
                "notapplicable",
                "not applicable",
                "resolved",
            }:
                inactive_rows += 1
    closable_ids = {
        subscription: {
            (str(record["imageDigest"]).casefold(), str(record["cveId"]).upper())
            for record in analysis.resolutions
        }
        for subscription, analysis in analyses.items()
    }
    subscriptions = sorted({subscription for subscription, _, _ in open_images})
    ordinals = {
        subscription: f"s{index}"
        for index, subscription in enumerate(
            (value for value in subscriptions if value), start=1
        )
    }
    total: Counter[str] = Counter()
    per_subscription: dict[str, Counter[str]] = {}
    for subscription, digest, cve in open_images:
        analysis = analyses.get(subscription)
        if not subscription:
            bucket = "scope_unmapped"
        elif analysis is None:
            bucket = "digest_absent_candidates"
        elif (digest, "") in closable_ids[subscription] or (
            digest,
            cve,
        ) in closable_ids[subscription]:
            bucket = "closable_by_inactive_row"
        elif digest in analysis.held_digests:
            bucket = "held_digest_unparsed"
        elif cve in analysis.active_cves.get(digest, frozenset()):
            bucket = "still_reported_active"
        elif digest in analysis.digests:
            bucket = "cve_absent_candidates"
        else:
            bucket = "digest_absent_candidates"
        total[bucket] += 1
        if subscription:
            per_subscription.setdefault(ordinals[subscription], Counter())[bucket] += 1
    counts = {name: total[name] for name in IMAGE_CLASSES}
    return {
        "fetched_image_rows": image_rows,
        "inactive_image_rows": inactive_rows,
        "fetched_subscriptions": len(by_subscription),
        "open_image_keys_in_scope": len(open_images),
        **counts,
        "fetch_complete": fetch_complete,
        "fetch_provider_verified": provider_verified,
        "by_subscription": {
            ordinal: {name: counter[name] for name in IMAGE_CLASSES}
            for ordinal, counter in sorted(
                per_subscription.items(), key=lambda item: int(item[0][1:])
            )
        },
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


def fetch_image_assessments(
    subscriptions: Sequence[str],
) -> tuple[list[dict[str, Any]], bool, bool]:
    """Fetch Defender assessments read-only from ARG.

    Returns the rows, whether paging was exhausted with no provider count
    conflict (``fetch_complete``), and whether the provider also reported a
    verifiable total (``az graph query`` usually does not).
    """
    from onboarding.azure_clients import AzureCliArgClient
    from onboarding.query_catalog import QueryCatalog

    spec = next(
        item for item in QueryCatalog().build(None) if item.name == "defender_assessments"
    )
    try:
        result = AzureCliArgClient(
            page_size=1000, max_pages=2000, timeout=300
        ).query_with_metadata(spec, list(subscriptions))
    except Exception as exc:
        raise MeasurementError(f"assessment fetch failed: {type(exc).__name__}") from exc
    complete = bool(result.complete) and not result.provider_count_conflict
    return [dict(row) for row in result.rows], complete, bool(result.provider_verified)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--table-uri", default=os.environ.get(TABLE_URI_ENV, ""))
    parser.add_argument("--json", action="store_true", help="print one JSON object to stdout")
    parser.add_argument("--cutoff", default=DEFAULT_CUTOFF, help="YYYY-MM-DD last-write cutoff")
    parser.add_argument("--min-resolved", type=int)
    parser.add_argument("--resolved-equals", type=int)
    parser.add_argument("--save-baseline", help="write the Mode A counts as JSON to PATH")
    parser.add_argument(
        "--compare-baseline",
        help="exit 1 if keys or resolved fell, or a non-image family's open count changed",
    )
    parser.add_argument(
        "--require-closable-zero",
        action="store_true",
        help="Mode B: exit 1 when any open image key is closable by an inactive row",
    )
    parser.add_argument(
        "--with-source",
        action="store_true",
        help="also fetch Defender image assessments read-only (Mode B)",
    )
    return parser


def _baseline_counts(report: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: report[key]
        for key in (
            "current_keys",
            "resolved_keys",
            "open_keys",
            "open_keys_by_source_family",
            "open_keys_by_target_kind",
            "keys_by_state",
        )
    }


def _baseline_failures(baseline: Mapping[str, Any], report: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    if report["current_keys"] < baseline["current_keys"]:
        failures.append("current keys decreased")
    if report["resolved_keys"] < baseline["resolved_keys"]:
        failures.append("resolved keys decreased")
    for field, image_member in (
        ("open_keys_by_target_kind", IMAGE_KIND),
        ("open_keys_by_source_family", "defender"),
    ):
        before = baseline.get(field, {})
        after = report[field]
        for name in sorted(set(before) | set(after)):
            if name != image_member and before.get(name, 0) != after.get(name, 0):
                failures.append(f"open keys changed outside {image_member} in {field}")
                break
    return failures


def run(argv: Sequence[str] | None = None, *, batches=None, fetch=None, now=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cutoff = _parse_time(args.cutoff)
        if cutoff is None:
            raise MeasurementError("invalid --cutoff")
        baseline = None
        if args.compare_baseline:
            try:
                with open(args.compare_baseline, encoding="utf-8") as handle:
                    baseline = json.load(handle)
                _baseline_failures(baseline, _baseline_counts(baseline))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise MeasurementError("baseline unreadable") from exc
        if batches is None:
            if not args.table_uri:
                raise MeasurementError(f"--table-uri or {TABLE_URI_ENV} is required")
            batches = read_observation_batches(args.table_uri)
        fold = ClosureFold()
        fold.add_batches(batches)
        report, open_images = fold.report(now=now or datetime.now(UTC), cutoff=cutoff)
        if args.with_source:
            subscriptions = sorted({sub for sub, _, _ in open_images if sub})
            rows, complete, verified = (fetch or fetch_image_assessments)(subscriptions)
            report["source"] = image_closure_counts(
                rows, open_images, fetch_complete=complete, provider_verified=verified
            )
        if args.save_baseline:
            with open(args.save_baseline, "w", encoding="utf-8") as handle:
                json.dump(_baseline_counts(report), handle, sort_keys=True, indent=2)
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
    failed = False
    if args.min_resolved is not None and resolved < args.min_resolved:
        print(f"resolved keys {resolved} < required {args.min_resolved}", file=sys.stderr)
        failed = True
    if args.resolved_equals is not None and resolved != args.resolved_equals:
        print(f"resolved keys {resolved} != expected {args.resolved_equals}", file=sys.stderr)
        failed = True
    if baseline is not None:
        for failure in _baseline_failures(baseline, report):
            print(f"baseline: {failure}", file=sys.stderr)
            failed = True
    if args.require_closable_zero:
        source = report.get("source")
        if source is None:
            print("--require-closable-zero needs --with-source", file=sys.stderr)
            return 2
        if source["closable_by_inactive_row"] > 0:
            print(
                f"closable_by_inactive_row {source['closable_by_inactive_row']} > 0",
                file=sys.stderr,
            )
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run())
