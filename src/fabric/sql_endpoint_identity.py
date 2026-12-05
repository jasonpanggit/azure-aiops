"""Comparison rules for Fabric SQL endpoint metadata."""

from uuid import UUID


def sql_endpoint_value_matches(field: str, supplied: str, selected: str) -> bool:
    """Compare hostnames and UUIDs by identity, and named SQL identifiers exactly."""
    if field == "server":
        return supplied.casefold() == selected.casefold()
    if field == "database":
        try:
            return UUID(supplied) == UUID(selected)
        except ValueError:
            pass
    return supplied == selected
