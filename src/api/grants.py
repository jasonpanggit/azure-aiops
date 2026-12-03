"""Subject-to-grant resolution shared by the runtime and isolated pilot."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .rbac import ROLE_ONTOLOGY_MAINTAINER, Grant, Principal


def grants_resolver(
    payload: Mapping[str, Any],
) -> Callable[[str, list[str]], tuple[Grant, ...]]:
    """Resolve configured grants without trusting client-supplied roles."""
    principals = {
        str(subject).casefold(): Principal.from_mapping(
            {"subject": subject, "grants": grants}
        )
        for subject, grants in payload.items()
    }

    def resolve(subject: str, roles: list[str]) -> tuple[Grant, ...]:
        principal = principals.get(subject.casefold())
        if principal is None:
            return ()
        # Maintenance always requires its own asserted role, not just identity.
        if not roles:
            return tuple(
                grant for grant in principal.grants
                if grant.role != ROLE_ONTOLOGY_MAINTAINER
            )
        asserted = set(roles)
        return tuple(grant for grant in principal.grants if grant.role in asserted)

    return resolve
