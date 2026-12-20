#!/usr/bin/env python3
"""Read-only audit of a OneLake Delta table's ``_delta_log``.

Reports commit versions, gaps, checkpoints and ages. It issues only GET requests for the paged log directory
listing and the optional ``_last_checkpoint``. It never reads table data or prints raw responses.

A Fabric capacity that is paused makes OneLake reads fail with errors such as "File not found ... _delta_log/N.json"
for files that exist. Check the capacity state before treating such an error as log loss. This script does not
resume or pause any capacity; resuming is a live mutation that needs its own authorization.

Usage:
    python scripts/audit_onelake_delta_log.py WORKSPACE LAKEHOUSE TABLE [--expect-version N ...] [--json]

WORKSPACE and LAKEHOUSE are the item names or ids used in the OneLake path. Credentials come from the standard
Azure identity chain (``DefaultAzureCredential``); no secret is accepted on the command line.
"""

from __future__ import annotations

import argparse
import itertools
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from typing import Any

ONELAKE_ENDPOINT = "https://onelake.dfs.fabric.microsoft.com"
STORAGE_SCOPE = "https://storage.azure.com/.default"
_COMMIT = re.compile(r"([0-9]{20})\.json")
_CHECKPOINT = re.compile(
    r"([0-9]{20})\.checkpoint(?:\.[0-9]{10}\.[0-9]{10}\.parquet"
    r"|\.[0-9A-Fa-f-]{36}\.(?:json|parquet)|\.parquet)"
)
MAX_LISTING_PAGES = 200
_SAFE_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,127}")
_ONELAKE_ORIGIN = urllib.parse.urlsplit(ONELAKE_ENDPOINT)

Fetch = Callable[[str], tuple[bytes, dict[str, str]]]


@dataclass(frozen=True)
class LogSummary:
    entries: int
    versions: tuple[int, ...]
    gaps: tuple[tuple[int, int], ...]
    missing: tuple[int, ...]
    missing_count: int
    checkpoints: tuple[int, ...]
    other_entries: int
    oldest_json: tuple[str, str] | None = None
    newest_json: tuple[str, str] | None = None
    expected_present: dict[int, bool] = field(default_factory=dict)


def validate_component(name: str, value: str) -> str:
    """Reject values that could change the request path, query or host."""
    if not _SAFE_COMPONENT.fullmatch(value) or ".." in value:
        raise ValueError(f"{name} contains characters that are not allowed in a OneLake path component")
    return value


def _modified(entry: dict[str, Any]) -> datetime | None:
    """Parse an RFC 1123 or ISO 8601 ``lastModified`` so ordering is chronological, not alphabetical."""
    raw = str(entry.get("lastModified", ""))
    for parse in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            parsed = parse(raw)
            return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except (TypeError, ValueError, OverflowError):
            continue
    return None


def summarize_log(entries: Sequence[dict[str, Any]], expect_versions: Sequence[int] = ()) -> LogSummary:
    present: set[int] = set()
    checkpoints: list[int] = []
    by_time: list[tuple[datetime, str]] = []
    other_entries = 0
    for entry in entries:
        name = str(entry.get("name", "")).rsplit("/", 1)[-1]
        if match := _COMMIT.fullmatch(name):
            present.add(int(match[1]))
            if (modified := _modified(entry)) is not None:
                by_time.append((modified, name))
        elif match := _CHECKPOINT.fullmatch(name):
            checkpoints.append(int(match[1]))
        else:
            other_entries += 1
    versions = tuple(sorted(present))
    gaps = tuple((a, b) for a, b in itertools.pairwise(versions) if b > a + 1)
    missing = tuple(itertools.islice((v for a, b in gaps for v in range(a + 1, b)), 25))
    oldest = min(by_time, default=None)
    newest = max(by_time, default=None)
    return LogSummary(
        entries=len(entries),
        versions=versions,
        gaps=gaps,
        missing=missing,
        missing_count=sum(b - a - 1 for a, b in gaps),
        checkpoints=tuple(sorted(checkpoints)),
        other_entries=other_entries,
        oldest_json=(oldest[1], oldest[0].isoformat()) if oldest else None,
        newest_json=(newest[1], newest[0].isoformat()) if newest else None,
        expected_present={v: v in present for v in expect_versions},
    )


def list_directory(fetch: Fetch, workspace: str, directory: str) -> list[dict[str, Any]]:
    """Page through a OneLake directory listing."""
    paths: list[dict[str, Any]] = []
    continuation = None
    seen: set[str] = set()
    for _ in range(MAX_LISTING_PAGES):
        query = {"resource": "filesystem", "recursive": "false", "directory": directory, "maxResults": "5000"}
        if continuation:
            query["continuation"] = continuation
        body, headers = fetch(
            f"{ONELAKE_ENDPOINT}/{urllib.parse.quote(workspace, safe='')}?" + urllib.parse.urlencode(query)
        )
        payload = json.loads(body)
        page = payload.get("paths") if isinstance(payload, dict) else None
        if not isinstance(page, list) or any(not isinstance(entry, dict) for entry in page):
            raise ValueError("the directory listing did not contain a valid paths array")
        paths.extend(page)
        continuation = {k.lower(): v for k, v in headers.items()}.get("x-ms-continuation")
        if not continuation:
            return paths
        if continuation in seen:
            raise ValueError("the listing repeated a continuation token; refusing to loop")
        seen.add(continuation)
    raise ValueError(f"the listing exceeded {MAX_LISTING_PAGES} pages")


def audit(
    fetch: Fetch, workspace: str, lakehouse: str, table: str, expect_versions: Sequence[int] = ()
) -> tuple[LogSummary, str | None]:
    for name, value in (("workspace", workspace), ("lakehouse", lakehouse), ("table", table)):
        validate_component(name, value)
    base = f"{lakehouse}/Tables/{table}/_delta_log"
    summary = summarize_log(list_directory(fetch, workspace, base), expect_versions)
    last_checkpoint = None
    if summary.checkpoints:
        try:
            quoted = "/".join(
                urllib.parse.quote(part, safe="")
                for part in (workspace, lakehouse, "Tables", table, "_delta_log", "_last_checkpoint")
            )
            body, _ = fetch(f"{ONELAKE_ENDPOINT}/{quoted}")
            payload = json.loads(body)
            version = payload.get("version") if isinstance(payload, dict) else None
            if type(version) is int and 0 <= version <= 2**63 - 1:
                last_checkpoint = json.dumps({"version": version}, separators=(",", ":"))
        except (urllib.error.URLError, OSError, ValueError):
            last_checkpoint = None
    return summary, last_checkpoint


def render(table: str, summary: LogSummary, last_checkpoint: str | None) -> str:
    lines = [
        f"table: {table}",
        f"log entries: {summary.entries} | json commits: {len(summary.versions)} | checkpoints: {len(summary.checkpoints)}",
    ]
    if summary.versions:
        lines.append(f"versions: min {summary.versions[0]} max {summary.versions[-1]}")
        lines.append(f"gaps (prev -> next): {list(summary.gaps[:20])} (total gaps: {len(summary.gaps)})")
        lines.append(f"missing versions between min and max: {summary.missing_count} {list(summary.missing)}")
    lines.append(f"checkpoint versions: {list(summary.checkpoints[:6])}")
    lines.append(f"other entries: {summary.other_entries}")
    if summary.checkpoints:
        lines.append(f"_last_checkpoint: {last_checkpoint if last_checkpoint is not None else 'unreadable'}")
    if summary.oldest_json and summary.newest_json:
        lines.append(f"oldest json: {summary.oldest_json[0]} {summary.oldest_json[1]}")
        lines.append(f"newest json: {summary.newest_json[0]} {summary.newest_json[1]}")
    for version, present in summary.expected_present.items():
        lines.append(f"version {version} present: {present}")
    return "\n".join(lines)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the bearer token must only ever go to the OneLake endpoint."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _token_fetch() -> Fetch:
    from azure.core.exceptions import ClientAuthenticationError
    from azure.identity import DefaultAzureCredential

    credential = DefaultAzureCredential()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def fetch(url: str) -> tuple[bytes, dict[str, str]]:
        destination = urllib.parse.urlsplit(url)
        if (destination.scheme, destination.netloc) != (_ONELAKE_ORIGIN.scheme, _ONELAKE_ORIGIN.netloc):
            raise ValueError("the request destination is not the OneLake HTTPS endpoint")
        try:
            token = credential.get_token(STORAGE_SCOPE).token
        except ClientAuthenticationError:
            raise urllib.error.URLError("OneLake token acquisition failed") from None
        request = urllib.request.Request(
            url, method="GET", headers={"Authorization": f"Bearer {token}", "x-ms-version": "2021-06-08"}
        )
        try:
            with opener.open(request, timeout=60) as response:
                return response.read(), dict(response.headers)
        except HTTPException:
            raise urllib.error.URLError("invalid OneLake HTTP response") from None

    return fetch


def main(argv: Sequence[str] | None = None, fetch: Fetch | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only audit of a OneLake Delta table's _delta_log.")
    parser.add_argument("workspace")
    parser.add_argument("lakehouse")
    parser.add_argument("table")
    parser.add_argument(
        "--expect-version", type=int, action="append", default=[], help="report whether this commit exists"
    )
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    try:
        summary, last_checkpoint = audit(
            fetch or _token_fetch(), args.workspace, args.lakehouse, args.table, args.expect_version
        )
    except json.JSONDecodeError:
        print("error: OneLake returned a response that is not valid JSON", file=sys.stderr)
        return 3
    except UnicodeDecodeError:
        print("error: OneLake returned a response that is not valid Unicode", file=sys.stderr)
        return 3
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (urllib.error.URLError, OSError) as exc:
        detail = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
        print(
            f"error: reading OneLake failed ({detail}). If the Fabric capacity is paused, reads fail even when the "
            "files exist; check the capacity state first. This script does not change the capacity.",
            file=sys.stderr,
        )
        return 3
    if args.as_json:
        print(
            json.dumps(
                {"table": args.table, "summary": summary.__dict__, "last_checkpoint": last_checkpoint}, default=list
            )
        )
    else:
        print(render(args.table, summary, last_checkpoint))
    if not summary.versions:
        print("warning: no commit files were found in the log", file=sys.stderr)
    empty = not summary.versions
    return 1 if empty or summary.missing_count or any(not p for p in summary.expected_present.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
