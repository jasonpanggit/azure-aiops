"""The one scope predicate every inventory SQL read applies.

``Scope.matches`` over the published attribution decides what an inventory request
may see: ``subscription`` attributes every family, ``environment`` attributes OS and
software rows only, and no row carries any other dimension. A constrained dimension a
family cannot attribute therefore matches nothing in that family. It is never ignored,
because ignoring it would widen what the caller is authorized to read.

Each SQL builder asks :func:`scope_predicate` for its family and either applies the
returned clause or, when the predicate is constant-false, answers empty without SQL.
"""

from __future__ import annotations

from collections.abc import Hashable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from api.scope import Scope, scope_attributes

from .models import _text

SQL_COLLATION = "Latin1_General_100_BIN2_UTF8"
ObservationFamily = Literal["os", "software", "paas"]

# Dimensions each published family can attribute; mirrors the in-memory scope rows.
ATTRIBUTABLE_DIMENSIONS: dict[str, frozenset[str]] = {
    "os": frozenset({"subscription", "environment"}),
    "software": frozenset({"subscription", "environment"}),
    "paas": frozenset({"subscription"}),
}
CONSTANT_FALSE = "1 = 0"


@dataclass(frozen=True)
class ScopePredicate:
    """A parameterized WHERE fragment; empty ``clause`` means unconstrained."""

    clause: str = ""
    parameters: tuple[str, ...] = ()

    @property
    def never(self) -> bool:
        """True when no row of the family can match, so no SQL is needed."""
        return self.clause == CONSTANT_FALSE

    def conditions(self) -> list[str]:
        """The fragment as a list to extend a WHERE condition list with."""
        return [self.clause] if self.clause else []


def scope_predicate(
    scope: Scope, family: ObservationFamily, *, collation: str = SQL_COLLATION,
    environment: bool = True,
) -> ScopePredicate:
    """Build the predicate selecting exactly the family rows ``Scope.matches`` accepts.

    With ``environment=False`` the environment clause is left out, so the predicate
    selects a superset and the caller applies ``scope_row_matches`` to every row; that is
    how environment text SQL cannot casefold exactly is matched.
    """
    attributable = ATTRIBUTABLE_DIMENSIONS.get(family)
    if attributable is None:
        raise ValueError(f"Unknown inventory observation family {family!r}")
    if not isinstance(scope, Scope):
        raise TypeError("Inventory queries require a server-derived Scope")
    if not scope.is_satisfiable() or set(scope.dimensions) - attributable:
        return ScopePredicate(CONSTANT_FALSE)
    parts: list[str] = []
    parameters: list[str] = []
    if subscriptions := sorted(scope.values("subscription")):
        parts.append(
            f"[subscription_scope_key] COLLATE {collation} IN "
            f"({', '.join('?' for _ in subscriptions)})"
        )
        parameters.extend(subscriptions)
    if environment and (environments := sorted(scope.values("environment"))):
        # Python: str.strip().casefold(); equal to this only for printable ASCII text,
        # which ``environment_pushdown`` guarantees before this clause is used.
        parts.append(
            f"LOWER(LTRIM(RTRIM([environment]))) COLLATE {collation} IN "
            f"({', '.join('?' for _ in environments)})"
        )
        parameters.extend(environments)
    return ScopePredicate(" AND ".join(parts), tuple(parameters))


def scope_environment_selected(scope: Scope) -> bool:
    """True when SQL must compare stored environment text for this scope."""
    return "environment" in scope.dimensions and not scope_predicate(scope, "os").never


def scope_cache_key(scope: Scope) -> Hashable:
    """Identify a scope by every dimension and value, never by a summary of them."""
    return (
        scope.is_satisfiable(),
        tuple(sorted((name, tuple(sorted(values))) for name, values in scope.dimensions.items())),
    )


def scope_environment_values_sql_comparable(scope: Scope) -> bool:
    """True when every environment value SQL would have to compare is printable ASCII.

    Scope values are already stripped and casefolded; subscription keys are compared by
    binary equality and unattributable dimensions are never compared at all.
    """
    return all(
        isinstance(value, str) and value.isascii() and value.isprintable()
        for value in scope.values("environment")
    )


def scope_row_family(row: Mapping[str, Any]) -> ObservationFamily:
    """The attribution family of a SQL row: OS-table rows carry an environment, others do not."""
    return "os" if row.get("row_origin", row.get("family")) == "os" else "paas"


def scope_row_matches(
    scope: Scope, row: Mapping[str, Any], family: ObservationFamily | None = None
) -> bool:
    """``Scope.matches`` over the attributes the in-memory service attributes for this row.

    Mirrors ``InventoryService._scoped``/``_scoped_software``/``_scoped_resources``:
    subscription for every family, plus the published environment (``Unknown`` when
    blank) for OS and software rows. Applied in Python, so environment text is
    normalized by ``str.strip().casefold()`` itself, never by SQL.
    """
    family = family or scope_row_family(row)
    attributes: dict[str, Any] = {"subscription_id": row.get("subscription_id")}
    if family in ("os", "software"):
        attributes["environment"] = _text(row.get("environment"), "Unknown")
    return scope.matches(scope_attributes(attributes))
