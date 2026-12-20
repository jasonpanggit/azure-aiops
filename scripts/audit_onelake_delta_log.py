#!/usr/bin/env python3
"""Read-only audit of a OneLake Delta table's ``_delta_log``.

Lists the log directory and reports commit versions, gaps, checkpoints and ages. It never reads table data and
prints no rows. Only two GET requests are issued: a directory listing and ``_last_checkpoint``.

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
from typing import Any

ONELAKE_ENDPOINT = "https://onelake.dfs.fabric.microsoft.com"
STORAGE_SCOPE = "https://storage.azure.com/.default"
_COMMIT = re.compile(r"([0-9]{20})\.json")
MAX_LISTING_PAGES = 200
_SAFE_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,127}")

Fetch = Callable[[str], tuple[bytes, dict[str, str]]]


@dataclass(frozen=True)
class LogSummary:
    entries: int
    versions: tuple[int, ...]
    gaps: tuple[tuple[int, int], ...]
    missing: tuple[int, ...]
    checkpoints: tuple[str, ...]
    others: tuple[str, ...]
    oldest_json: tuple[str, str] | None = None
    newest_json: tuple[str, str] | None = None
    expected_present: dict[int, bool] = field(default_factory=dict)


def validate_component(name: str, value: str) -> str:
    """Reject values that could change the request path, query or host."""
    if not _SAFE_COMPONENT.fullmatch(value) or ".." in value:
        raise ValueError(f"{name} contains characters that are not allowed in a OneLake path component")
    return value


def _modified(entry: dict[str, Any]) -> datetime:
    """Parse an RFC 1123 or ISO 8601 ``lastModified`` so ordering is chronological, not alphabetical."""
    raw = str(entry.get("lastModified", ""))
    for parse in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            parsed = parse(raw)
        except (TypeError, ValueError):
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return datetime.min.replace(tzinfo=UTC)


def summarize_log(entries: Sequence[dict[str, Any]], expect_versions: Sequence[int] = ()) -> LogSummary:
    names = sorted((str(e.get("name", "")).rsplit("/", 1)[-1], e) for e in entries)
    versions = tuple(sorted(int(m.group(1)) for n, _ in names if (m := _COMMIT.fullmatch(n))))
    checkpoints = tuple(n for n, _ in names if ".checkpoint." in n or n.endswith(".checkpoint.parquet"))
    others = tuple(n for n, _ in names if not _COMMIT.fullmatch(n) and n not in checkpoints)
    gaps = tuple((a, b) for a, b in itertools.pairwise(versions) if b != a + 1)
    missing = tuple(sorted(set(range(versions[0], versions[-1] + 1)) - set(versions))) if versions else ()
    by_time = sorted(((_modified(e), str(e.get("lastModified", "")), n) for n, e in names if _COMMIT.fullmatch(n)))
    present = set(versions)
    return LogSummary(
        entries=len(names),
        versions=versions,
        gaps=gaps,
        missing=missing,
        checkpoints=checkpoints,
        others=others,
        oldest_json=(by_time[0][2], by_time[0][1]) if by_time else None,
        newest_json=(by_time[-1][2], by_time[-1][1]) if by_time else None,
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
        body, headers = fetch(f"{ONELAKE_ENDPOINT}/{urllib.parse.quote(workspace, safe='')}?" + urllib.parse.urlencode(query))
        paths.extend(json.loads(body).get("paths", []))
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
            quoted = "/".join(urllib.parse.quote(part, safe="") for part in (workspace, lakehouse, "Tables", table, "_delta_log", "_last_checkpoint"))
            body, _ = fetch(f"{ONELAKE_ENDPOINT}/{quoted}")
            last_checkpoint = body.decode("utf-8", "replace")[:200]
        except (urllib.error.URLError, OSError):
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
        lines.append(f"missing versions between min and max: {len(summary.missing)} {list(summary.missing[:25])}")
    lines.append(f"checkpoints: {list(summary.checkpoints[:6])}")
    lines.append(f"other entries: {list(summary.others[:10])}")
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
    from azure.identity import DefaultAzureCredential

    credential = DefaultAzureCredential()
    opener = urllib.request.build_opener(_NoRedirect)

    def fetch(url: str) -> tuple[bytes, dict[str, str]]:
        token = credential.get_token(STORAGE_SCOPE).token
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "x-ms-version": "2021-06-08"})
        with opener.open(request, timeout=60) as response:
            return response.read(), dict(response.headers)

    return fetch


def main(argv: Sequence[str] | None = None, fetch: Fetch | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only audit of a OneLake Delta table's _delta_log.")
    parser.add_argument("workspace")
    parser.add_argument("lakehouse")
    parser.add_argument("table")
    parser.add_argument("--expect-version", type=int, action="append", default=[], help="report whether this commit exists")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    try:
        summary, last_checkpoint = audit(
            fetch or _token_fetch(), args.workspace, args.lakehouse, args.table, args.expect_version
        )
    except json.JSONDecodeError:
        print("error: OneLake returned a response that is not valid JSON", file=sys.stderr)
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
        print(json.dumps({"table": args.table, "summary": summary.__dict__, "last_checkpoint": last_checkpoint}, default=list))
    else:
        print(render(args.table, summary, last_checkpoint))
    if not summary.versions:
        print("warning: no commit files were found in the log", file=sys.stderr)
    empty = not summary.versions
    return 1 if empty or summary.missing or any(not p for p in summary.expected_present.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
