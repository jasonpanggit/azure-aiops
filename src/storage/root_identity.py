"""Canonical identities for comparing storage capability roots."""

from __future__ import annotations

import posixpath
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import combinations, product
from pathlib import Path
from urllib.parse import unquote, urlparse


def _decoding_variants(value: str) -> tuple[str, ...]:
    """Keep literal and decoded forms because clients may decode differently."""
    variants = [value]
    while (decoded := unquote(value)) != value:
        value = decoded
        variants.append(value)
    return tuple(variants)


@dataclass(frozen=True)
class _CapabilityRoot:
    kind: str
    authorities: tuple[str, ...]
    paths: tuple[str, ...]


def _capability_root(root: str) -> _CapabilityRoot:
    text = root.strip()
    if not text:
        raise ValueError("capability root must not be empty")
    parsed = urlparse(text)
    if parsed.scheme in {"abfs", "abfss"}:
        return _CapabilityRoot(
            kind="onelake",
            authorities=tuple(
                value.casefold() for value in _decoding_variants(parsed.netloc)
            ),
            paths=tuple(
                posixpath.normpath("/" + value.lstrip("/")).casefold()
                for value in _decoding_variants(parsed.path)
            ),
        )
    return _CapabilityRoot(
        kind="local",
        authorities=("",),
        paths=(str(Path(text).expanduser().resolve()).casefold(),),
    )


def capability_root_identity(root: str) -> tuple[str, str]:
    """Return a canonical identity; use overlap checks to establish isolation."""
    identity = _capability_root(root)
    if identity.kind == "local":
        return identity.kind, identity.paths[-1]
    return identity.kind, (identity.authorities[-1] + identity.paths[-1]).rstrip("/")


def _paths_overlap(kind: str, left: str, right: str) -> bool:
    if kind == "local":
        left_path, right_path = Path(left), Path(right)
        return left_path.is_relative_to(right_path) or right_path.is_relative_to(
            left_path
        )
    return (
        left == right
        or left.startswith(right.rstrip("/") + "/")
        or right.startswith(left.rstrip("/") + "/")
    )


def _same_namespace(left: _CapabilityRoot, right: _CapabilityRoot) -> bool:
    return left.kind == right.kind and not set(left.authorities).isdisjoint(
        right.authorities
    )


def _roots_overlap(left: _CapabilityRoot, right: _CapabilityRoot) -> bool:
    return _same_namespace(left, right) and any(
        _paths_overlap(left.kind, left_path, right_path)
        for left_path, right_path in product(left.paths, right.paths)
    )


def capability_roots_overlap(left: str, right: str) -> bool:
    """Return whether two capability roots alias or contain one another."""
    return _roots_overlap(_capability_root(left), _capability_root(right))


def capability_roots_are_distinct(roots: Iterable[str]) -> bool:
    """Return whether capability roots have no potentially equal identity."""
    identities = [_capability_root(root) for root in roots]
    return all(
        not _same_namespace(left, right) or set(left.paths).isdisjoint(right.paths)
        for left, right in combinations(identities, 2)
    )


def capability_roots_are_disjoint(roots: Iterable[str]) -> bool:
    """Return whether capability roots are pairwise non-overlapping."""
    identities = [_capability_root(root) for root in roots]
    return all(
        not _roots_overlap(left, right)
        for left, right in combinations(identities, 2)
    )
