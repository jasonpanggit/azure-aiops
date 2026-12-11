"""Scope-aware review of software normalization mappings.

Mapping list, detail and approve/reject need only the revisioned mapping
repository and the caller's scope. They never read inventory rows, so this
service has no dependency on the in-memory inventory snapshot.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .mapping_repository import (
    MappingNotFound,
    SoftwareMapping,
    SoftwareMappingRepository,
)
from .software_normalization import scopes_overlap


def _scope_from_mapping(values: dict[str, Any]):
    from api.scope import Scope

    return Scope.from_mapping(values)


class MappingReadService:
    """Lists, resolves and decides mappings visible inside a supplied scope."""

    def __init__(
        self,
        repository: SoftwareMappingRepository,
        *,
        observed_at: Callable[[], str] | None = None,
    ) -> None:
        self.repository = repository
        self._observed_at = observed_at

    @property
    def observed_at(self) -> str:
        """Timestamp cited by mapping evidence.

        A caller that holds an inventory snapshot supplies its observation time.
        Otherwise the evidence cites when the mapping document last changed.
        """
        if self._observed_at is not None:
            return self._observed_at()
        return self.repository.read().updated_at

    def _visible(
        self, scope: Any, mappings: tuple[SoftwareMapping, ...]
    ) -> tuple[SoftwareMapping, ...]:
        return tuple(
            sorted(
                (
                    item
                    for item in mappings
                    if scopes_overlap(scope, _scope_from_mapping(item.scope_predicate))
                ),
                key=lambda item: (item.status, item.raw_name.casefold(), item.mapping_id),
            )
        )

    def mapping_collection(
        self, scope: Any, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any]:
        snapshot = self.repository.read()
        mappings = self._visible(scope, snapshot.mappings)
        warnings = [
            "One or more mapping suggestions failed validation."
            for item in mappings
            if item.provenance.get("validation_error")
        ]
        return {
            "data": {
                "mappings": [item.to_dict() for item in mappings[offset : offset + limit]],
                "repository_revision": snapshot.repository_revision,
                "requested_scope": scope.to_dict(),
            },
            "total": len(mappings),
            "warnings": list(dict.fromkeys(warnings)),
        }

    def mapping_detail(self, mapping_id: str, scope: Any) -> dict[str, Any] | None:
        item = next(
            (
                candidate
                for candidate in self._visible(scope, self.repository.read().mappings)
                if candidate.mapping_id == mapping_id
            ),
            None,
        )
        if item is None:
            return None
        return {
            "data": {"mapping": item.to_dict(), "requested_scope": scope.to_dict()},
            "total": 1,
            "warnings": (
                ["Mapping suggestion failed validation."]
                if item.provenance.get("validation_error")
                else []
            ),
        }

    def decide(
        self,
        mapping_id: str,
        scope: Any,
        *,
        decision: str,
        expected_revision: int,
        actor: str,
        reason: str = "",
    ) -> SoftwareMapping:
        """Approve or reject a mapping visible in ``scope``.

        Visibility is checked before any mutation so an operator cannot probe or
        change a mapping outside the effective scope. Raises ``MappingNotFound``
        for an unknown or invisible id; revision and status conflicts propagate
        from the repository unchanged.
        """
        if self.mapping_detail(mapping_id, scope) is None:
            raise MappingNotFound(f"Software mapping {mapping_id!r} was not found")
        return self.repository.decide(
            mapping_id,
            decision=decision,
            expected_revision=expected_revision,
            actor=actor,
            scope_snapshot=scope.to_dict(),
            reason=reason,
        )
