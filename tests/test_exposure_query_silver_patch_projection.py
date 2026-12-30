"""Regression coverage for the silver-patch exposure query projection.

Guards against a shared-column/projection drift: `_PAGE_COLUMNS` is reused to
select from both the Gold `gold_exposure_facts` table and the live
silver-patch CTE. If a column is added to `_PAGE_COLUMNS` (for example
`finding_title`, added alongside the Gold schema in PR #210) without also
adding a matching alias to the silver-patch `source_projection`, SQL Server
raises `Invalid column name` for every live silver-patch query
(target_kind=server, source_family=aum) even though the Gold-backed path
remains healthy.
"""

from __future__ import annotations

import re
import sqlite3

from src.api.exposure_query import (
    _PAGE_COLUMNS,
    ExposureAuthorization,
    ExposureFilter,
    ExposureQuery,
    _compile_silver_patch_queries,
    _SilverPatchSnapshot,
)


def _authorization() -> ExposureAuthorization:
    return ExposureAuthorization(
        subject="test-subject",
        tenant_id="tenant-1",
        connection_ids=("connection-1",),
        connection_subscriptions={"connection-1": "sub-1"},
    )


def _snapshot() -> _SilverPatchSnapshot:
    return _SilverPatchSnapshot(
        generation="silver-patch:2024-01-01T00:00:00Z",
        ingestion_run_id="run-1",
        completeness="complete",
        freshness_state="fresh",
        freshness_at="2024-01-01T00:00:00Z",
        represented_connections=1,
        expected_connections=1,
    )


def _query() -> ExposureQuery:
    return ExposureQuery(
        filters=(
            ExposureFilter(field="target_kind", operator="eq", value="server"),
            ExposureFilter(field="source_family", operator="eq", value="aum"),
        ),
    )


def test_silver_patch_projection_aliases_every_shared_page_column() -> None:
    """Every `_PAGE_COLUMNS` entry must be selectable from the silver_patch CTE."""
    compiled = _compile_silver_patch_queries(
        _authorization(),
        snapshot=_snapshot(),
        query=_query(),
        after=None,
        schema="dbo",
    )
    base_cte_match = re.search(
        r"WITH \[silver_patch\] AS \(SELECT (.*?) FROM \[dbo\]\.\[silver_patch_snapshot_findings\]",
        compiled.page_sql,
        re.DOTALL,
    )
    assert base_cte_match, "expected a [silver_patch] CTE in the compiled page SQL"
    source_projection = base_cte_match.group(1)
    for column in _PAGE_COLUMNS:
        assert f"AS [{column}]" in source_projection, (
            f"silver_patch source_projection is missing an alias for "
            f"[{column}]; selecting it from [silver_patch] will raise "
            f"'Invalid column name' at query time"
        )


def test_silver_patch_queries_keep_only_the_latest_attempt_of_each_update() -> None:
    """A failed attempt followed by a successful install must not stay listed as pending."""
    compiled = _compile_silver_patch_queries(
        _authorization(), snapshot=_snapshot(), query=_query(), after=None, schema="dbo"
    )
    # Run the compiled CTE on SQLite; only the SQL Server date conversion needs replacing.
    scoped = compiled.page_sql.split(", [deduped] AS (")[0].replace(
        "TRY_CONVERT(datetimeoffset, NULLIF([last_modified], ''))", "NULLIF([last_modified], '')"
    )
    columns = (
        "tenant_id", "subscription_id", "connection_id", "ingestion_run_id", "resource_id", "target_resource_id",
        "kb_id", "status", "last_modified", "severity", "update_name", "timestamp",
    )
    attempts = [
        ("KB1", "missing", "2026-09-13T01:00:00Z"),
        ("KB2", "installation_failed", "2026-09-13T01:00:00Z"),
        ("KB2", "installed", "2026-09-13T03:00:00Z"),
        ("KB3", "installed", "2026-09-13T01:00:00Z"),
        ("KB3", "installation_failed", "2026-09-13T02:00:00Z"),
        ("KB4", "installation_failed", "2026-09-13T01:00:00Z"),
        ("KB4", "installed", "2026-09-13T01:00:00Z"),
        ("KB5", "installation_failed", "2026-09-13T01:00:00Z"),
        ("KB5", "installation_failed", "2026-09-13T01:00:00Z"),
    ]
    database = sqlite3.connect(":memory:")
    database.execute("ATTACH ':memory:' AS dbo")
    database.execute(f"CREATE TABLE dbo.silver_patch_snapshot_findings ({', '.join(columns)})")
    for index, (kb, status, modified) in enumerate(attempts):
        database.execute(
            f"INSERT INTO dbo.silver_patch_snapshot_findings VALUES ({', '.join('?' * len(columns))})",
            ("tenant-1", "sub-1", "connection-1", "run-1", f"row-{9 - index}", "/vm-1", kb, status, modified,
             "critical", f"Update {kb}", "2026-09-14T00:00:00Z"),
        )

    rows = database.execute(
        f"{scoped} SELECT [weakness_id], [source_state], [active], [fact_id] FROM [scoped] ORDER BY [weakness_id]",
        compiled.parameters,
    ).fetchall()

    assert [row[:3] for row in rows] == [
        ("KB1", "missing", 1),
        ("KB2", "installed", 0),
        ("KB3", "installation_failed", 1),
        ("KB4", "installed", 0),
        ("KB5", "installation_failed", 1),
    ]
    # Tied rows resolve the same way every time, so counts, facets and pages agree.
    assert rows[-1][3] == "row-1"


def test_silver_patch_projection_derives_finding_title_from_update_name() -> None:
    """finding_title should surface the AUM update_name, not a hardcoded value."""
    compiled = _compile_silver_patch_queries(
        _authorization(),
        snapshot=_snapshot(),
        query=_query(),
        after=None,
        schema="dbo",
    )
    assert "NULLIF([update_name], '') AS [finding_title]" in compiled.page_sql
    for column in ("target_id", "weakness_id", "image_digest"):
        assert f"COUNT_BIG(DISTINCT NULLIF(LOWER([{column}]), ''))" in compiled.count_sql
