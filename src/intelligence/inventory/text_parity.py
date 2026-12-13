"""Text matching shared by the in-memory read port and the SQL adapter's exact path.

SQL ``LOWER``/``LTRIM``/``RTRIM`` and collation equal Python ``str.strip().casefold()``
only for printable ASCII, so SQL never decides a casefolded or stripped comparison over
other text. The SQL adapter reads a bounded, generation-pinned superset instead and
applies these very functions, so both implementations answer identically by
construction rather than by translation.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

_LISTING_QUERY_FIELDS = ("resource_name", "resource_id", "resource_type")
_FACET_KEYS = ("family", "resource_type", "resource_group")


def sql_text_safe(value: Any) -> bool:
    """True when SQL can compare ``value`` exactly: printable ASCII without trailing spaces.

    Trailing spaces are excluded because SQL ``=`` ignores them while Python does not.
    """
    return (
        isinstance(value, str) and value.isascii() and value.isprintable()
        and not value.endswith(" ")
    )


def listing_row_matches(
    row: Mapping[str, Any], *, family: str | None = None, resource_type: str | None = None,
    resource_group: str | None = None, query: str | None = None, resource_id: str | None = None,
) -> bool:
    """The listing filters of ``InventoryReadPort.list_resources``, for one projected row."""
    if family and row.get("family") != family:
        return False
    if resource_type and str(row.get("resource_type") or "").casefold() != resource_type.casefold():
        return False
    if resource_group and str(row.get("resource_group") or "").casefold() != resource_group.casefold():
        return False
    if resource_id and str(row.get("resource_id") or "").casefold() != resource_id.casefold():
        return False
    if query:
        wanted = query.casefold()
        if not any(wanted in str(row.get(key) or "").casefold() for key in _LISTING_QUERY_FIELDS):
            return False
    return True


def facets_for_rows(rows: Iterable[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Count family, resource type and resource group over a complete scoped listing."""
    rows = list(rows)
    return {
        key: [
            {"value": value, "count": count}
            for value, count in sorted(
                Counter(str(row.get(key) or "") for row in rows).items()
            )
            if value
        ]
        for key in _FACET_KEYS
    }
