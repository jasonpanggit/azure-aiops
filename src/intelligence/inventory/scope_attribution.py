"""Warn when a request scope selects a dimension inventory observations cannot satisfy.

Published inventory rows carry attribution for ``subscription`` (every family) and
``environment`` (OS and software only). Any other dimension never matches a row, so a
scope using one yields an empty page that is indistinguishable from a genuinely empty
estate. The warning is derived from the effective scope alone, so every implementation
(in-memory, SQL-routed, group readers) produces the same text. It names dimensions and
families only; request values are never echoed and row semantics are never changed.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import-time typing only
    from api.scope import Scope

SCOPE_DIMENSION_NOT_ATTRIBUTABLE = "scope_dimension_not_attributable"

INVENTORY_FAMILIES: tuple[str, ...] = ("os", "software", "paas")
# Dimensions no inventory family publishes (``subscription_connection`` is also
# qualified ``unsupported`` separately).
UNATTRIBUTABLE_DIMENSIONS: frozenset[str] = frozenset({
    "business_service", "application", "owner", "support_team", "region", "criticality",
    "subscription_connection",
})
# Dimensions published by some families only: dimension -> families that carry it.
_PARTIAL_DIMENSIONS: dict[str, frozenset[str]] = {"environment": frozenset({"os", "software"})}


def scope_dimension_warnings(
    scope: Scope, families: Iterable[str] = INVENTORY_FAMILIES
) -> list[str]:
    """Return the single coded warning for dimensions the answered families cannot match."""
    if not scope.is_satisfiable():
        return []
    answered = tuple(family for family in INVENTORY_FAMILIES if family in set(families))
    dimensions: set[str] = set()
    affected: set[str] = set()
    for dimension in scope.dimensions:
        if dimension in UNATTRIBUTABLE_DIMENSIONS:
            missing = set(answered)
        elif dimension in _PARTIAL_DIMENSIONS:
            missing = set(answered) - _PARTIAL_DIMENSIONS[dimension]
        else:
            continue
        if missing:
            dimensions.add(dimension)
            affected |= missing
    if not dimensions:
        return []
    return [(
        f"{SCOPE_DIMENSION_NOT_ATTRIBUTABLE}: dimensions={','.join(sorted(dimensions))}; "
        f"families={','.join(family for family in INVENTORY_FAMILIES if family in affected)}. "
        "Inventory observations carry no attribution for these dimensions in these families, "
        "so results for this scope are empty and do not establish zero resources."
    )]
