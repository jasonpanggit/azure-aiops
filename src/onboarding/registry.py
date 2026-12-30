"""Durable registry of subscription connections.

Persistence is secret-free by construction: only ``secret_ref`` pointers are
written to storage. Storage is pluggable (see :mod:`onboarding.store`):
a single JSON file for local dev, or a OneLake document when ``AIOPS_HOME``
points at Fabric -- same code path either way.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ontology.subscription_connection import SubscriptionConnection
from storage.onelake_documents import DocumentSnapshot

from .credentials import redact_reference
from .metadata import BusinessMetadata
from .store import RegistryStore, RegistryStoreConflictError, default_store

REGISTRY_VERSION = 1


class ConnectionNotFoundError(LookupError):
    """Raised when a connection id is not present in the registry."""


class DuplicateConnectionError(ValueError):
    """Raised when creating a connection id that already exists."""


class RegistryConflictError(RuntimeError):
    """Raised when a concurrent writer modified the registry mid-update."""


@dataclass(frozen=True)
class RegistrySnapshot:
    """Opaque identity of one registry read for a later conditional mutation."""

    revision: int
    _location: str = field(repr=False)
    _etag: str | None = field(repr=False)


def validate_registry_snapshot(
    payload: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], int]:
    """Validate and normalize registry identities without hiding malformed rows."""
    if not isinstance(payload, Mapping):
        raise RegistryConflictError("registry must be an object")
    if payload.keys() - {"version", "revision", "connections"}:
        raise RegistryConflictError("registry contains unsupported fields")
    if "version" in payload and (
        type(payload["version"]) is not int or payload["version"] != REGISTRY_VERSION
    ):
        raise RegistryConflictError("registry version is unsupported")
    revision = payload.get("revision", 0)
    if type(revision) is not int or revision < 0:
        raise RegistryConflictError("registry revision must be a nonnegative integer")
    rows = payload.get("connections", [] if not payload else None)
    if not isinstance(rows, list):
        raise RegistryConflictError("registry connections must be a list")
    normalized = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            raise RegistryConflictError("registry contains an invalid connection")
        identities = [
            row[key] for key in ("connection_id", "connectionId")
            if key in row and row[key] not in (None, "")
        ]
        if not identities or any(
            not isinstance(value, str) or not value.strip() for value in identities
        ):
            raise RegistryConflictError("registry contains a connection without an ID")
        connection_id = identities[0].strip()
        folded = connection_id.casefold()
        if folded in seen or any(value.strip().casefold() != folded for value in identities):
            raise RegistryConflictError("registry connection identity is ambiguous")
        active = row.get("is_active", row.get("active", True))
        if type(active) is not bool or (
            "is_active" in row and "active" in row and row["active"] is not active
        ):
            raise RegistryConflictError("registry connection active state is invalid")
        if row.get("metadata") is not None and not isinstance(row["metadata"], Mapping):
            raise RegistryConflictError("registry connection metadata is invalid")
        seen.add(folded)
        normalized.append({**row, "connection_id": connection_id, "is_active": active})
    return normalized, revision


class ConnectionRegistry:
    """File-backed store for :class:`SubscriptionConnection` records.

    Each mutation conditionally writes the snapshot it read. Callers that make
    decisions from an earlier read can pass its snapshot token to bind that
    decision to the mutation as well.
    """

    def __init__(
        self,
        root: str,
        *,
        store: RegistryStore | None = None,
        require_unique_ids: bool = False,
    ) -> None:
        self.root = str(root)
        self.store = store or default_store(self.root)
        self._require_unique_ids = require_unique_ids

    def load(self) -> dict[str, SubscriptionConnection]:
        return self._load_with_revision()[0]

    def revision(self) -> int:
        return self._load_with_revision()[1]

    def _load_with_revision(
        self, *, require_unique_ids: bool = False
    ) -> tuple[dict[str, SubscriptionConnection], int]:
        strict = self._require_unique_ids or require_unique_ids
        payload = self.store.read_or_raise() if strict else self._read()
        return self._decode(payload, strict=strict)

    def _load_with_snapshot(
        self, *, require_unique_ids: bool = False
    ) -> tuple[dict[str, SubscriptionConnection], int, DocumentSnapshot]:
        try:
            snapshot = self.store.read_snapshot()
        except RegistryStoreConflictError as exc:
            raise RegistryConflictError(str(exc)) from exc
        connections, revision = self._decode(
            snapshot.payload, strict=self._require_unique_ids or require_unique_ids
        )
        return connections, revision, snapshot

    @staticmethod
    def _decode(
        payload: dict[str, Any], *, strict: bool
    ) -> tuple[dict[str, SubscriptionConnection], int]:
        if strict:
            rows, revision = validate_registry_snapshot(payload)
        else:
            rows = payload.get("connections") or []
            revision = int(payload.get("revision", 0) or 0)
        connections: dict[str, SubscriptionConnection] = {}
        for row in rows:
            connection = SubscriptionConnection.from_mapping(row)
            if connection is None:
                if strict:
                    raise RegistryConflictError("registry contains a connection without an ID")
                continue
            connections[connection.connection_id] = connection
        return connections, revision

    def _snapshot_token(
        self, revision: int, snapshot: DocumentSnapshot
    ) -> RegistrySnapshot:
        return RegistrySnapshot(
            revision=revision, _location=self.store.snapshot_location, _etag=snapshot.etag
        )

    def _check_snapshot(
        self, expected: RegistrySnapshot | None, revision: int, snapshot: DocumentSnapshot
    ) -> None:
        if expected is not None and expected != self._snapshot_token(revision, snapshot):
            raise RegistryConflictError("Registry revision or snapshot changed; reload and retry")

    def list(self, *, include_disabled: bool = True) -> list[SubscriptionConnection]:
        return self.list_with_revision(include_disabled=include_disabled)[0]

    def list_with_revision(
        self, *, include_disabled: bool = True
    ) -> tuple[list[SubscriptionConnection], int]:
        """Return connections and the revision of the same registry snapshot."""
        loaded, revision = self._load_with_revision()
        connections = sorted(loaded.values(), key=lambda item: item.connection_id)
        if include_disabled:
            return connections, revision
        return [item for item in connections if item.is_active], revision

    def list_with_snapshot(
        self, *, include_disabled: bool = True
    ) -> tuple[list[SubscriptionConnection], int, RegistrySnapshot]:
        """Return connections and a token for the exact observed registry document."""
        loaded, revision, snapshot = self._load_with_snapshot()
        connections = sorted(loaded.values(), key=lambda item: item.connection_id)
        if not include_disabled:
            connections = [item for item in connections if item.is_active]
        return connections, revision, self._snapshot_token(revision, snapshot)

    def get(self, connection_id: str) -> SubscriptionConnection:
        return self.get_with_revision(connection_id)[0]

    def get_with_revision(
        self, connection_id: str
    ) -> tuple[SubscriptionConnection, int]:
        connections, revision = self._load_with_revision()
        return self._find(connections, connection_id), revision

    def get_with_snapshot(
        self, connection_id: str
    ) -> tuple[SubscriptionConnection, int, RegistrySnapshot]:
        """Return a connection and a token for the exact observed registry document."""
        connections, revision, snapshot = self._load_with_snapshot()
        return (
            self._find(connections, connection_id),
            revision,
            self._snapshot_token(revision, snapshot),
        )

    @staticmethod
    def _find(
        connections: dict[str, SubscriptionConnection], connection_id: str
    ) -> SubscriptionConnection:
        key = str(connection_id or "").strip()
        if key in connections:
            return connections[key]
        folded = key.casefold()
        for candidate in connections.values():
            if candidate.connection_id.casefold() == folded:
                return candidate
        raise ConnectionNotFoundError(f"Subscription connection '{connection_id}' is not registered")

    def exists(self, connection_id: str) -> bool:
        try:
            self.get(connection_id)
        except ConnectionNotFoundError:
            return False
        return True

    def add(
        self,
        connection: SubscriptionConnection,
        *,
        unique_id_case_insensitive: bool = False,
    ) -> SubscriptionConnection:
        """Add a connection, optionally rejecting case-insensitive ID collisions."""
        connections, revision, snapshot = self._load_with_snapshot()
        self._insert_checked(
            connections,
            connection,
            unique_id_case_insensitive=(
                self._require_unique_ids or unique_id_case_insensitive
            ),
        )
        self._write(connections, expected_revision=revision, snapshot=snapshot)
        return connection

    def add_many(
        self,
        additions: list[SubscriptionConnection],
        *,
        expected_revision: int,
        expected_snapshot: RegistrySnapshot | None = None,
    ) -> list[SubscriptionConnection]:
        """Add connections atomically, optionally binding an earlier snapshot."""
        if (
            not isinstance(additions, list)
            or not additions
            or any(
                not isinstance(connection, SubscriptionConnection)
                for connection in additions
            )
        ):
            raise ValueError("connections must be a nonempty list of subscription connections")
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("expected_revision must be a nonnegative integer")
        connections, revision, snapshot = self._load_with_snapshot(require_unique_ids=True)
        if expected_revision != revision:
            raise RegistryConflictError(
                f"Registry revision {revision} does not match expected {expected_revision}; "
                "reload the connections and retry"
            )
        self._check_snapshot(expected_snapshot, revision, snapshot)
        for connection in additions:
            self._insert_checked(
                connections,
                connection,
                unique_id_case_insensitive=True,
            )
        self._write(connections, expected_revision=revision, snapshot=snapshot)
        return list(additions)

    def advance_revision(
        self, *, expected_revision: int, expected_snapshot: RegistrySnapshot
    ) -> None:
        """Invalidate an observed registry snapshot without changing its records."""
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("expected_revision must be a nonnegative integer")
        if not isinstance(expected_snapshot, RegistrySnapshot):
            raise TypeError("expected_snapshot must be a registry snapshot")
        _, revision, snapshot = self._load_with_snapshot(require_unique_ids=True)
        if revision != expected_revision:
            raise RegistryConflictError("Registry revision changed; reload and retry")
        self._check_snapshot(expected_snapshot, revision, snapshot)
        payload = copy.deepcopy(snapshot.payload)
        if not payload:
            payload = {"version": REGISTRY_VERSION, "connections": []}
        payload["revision"] = revision + 1
        try:
            self.store.write(payload, expected_revision=revision, snapshot=snapshot)
        except RegistryStoreConflictError as exc:
            raise RegistryConflictError(str(exc)) from exc

    def fence_source_run(self, assert_lock_held: Callable[[], None]) -> None:
        """Invalidate earlier registry writes before a new source run proceeds."""
        for _ in range(3):
            _, revision, snapshot = self.list_with_snapshot()
            assert_lock_held()
            try:
                self.advance_revision(expected_revision=revision, expected_snapshot=snapshot)
            except RegistryConflictError:
                continue
            assert_lock_held()
            return
        raise RegistryConflictError("Registry changed repeatedly while fencing source run")

    @staticmethod
    def _insert_checked(
        connections: dict[str, SubscriptionConnection],
        connection: SubscriptionConnection,
        *,
        unique_id_case_insensitive: bool,
    ) -> None:
        if connection.connection_id in connections or (
            unique_id_case_insensitive
            and any(
                existing_id.casefold() == connection.connection_id.casefold()
                for existing_id in connections
            )
        ):
            raise DuplicateConnectionError(
                f"Subscription connection '{connection.connection_id}' already exists"
            )
        check_subscription_free(
            connections.values(),
            connection.connection_id,
            connection.tenant_id,
            connection.subscription_id,
        )
        connections[connection.connection_id] = connection

    def save(
        self,
        connection: SubscriptionConnection,
        *,
        expected_revision: int | None = None,
        expected_snapshot: RegistrySnapshot | None = None,
    ) -> SubscriptionConnection:
        """Save a connection, optionally binding the read used to update it."""
        connections, revision, snapshot = self._load_with_snapshot()
        if expected_revision is not None and expected_revision != revision:
            raise RegistryConflictError(
                f"Registry revision {revision} does not match expected {expected_revision}; "
                "reload the connection and retry"
            )
        self._check_snapshot(expected_snapshot, revision, snapshot)
        previous = connections.get(connection.connection_id)
        if previous is None:
            raise ConnectionNotFoundError(
                f"Subscription connection '{connection.connection_id}' is not registered"
            )
        # Only activation is checked, so records already in a duplicate state can
        # still be updated or disabled.
        if connection.is_active and not previous.is_active:
            check_subscription_free(
                connections.values(),
                connection.connection_id,
                connection.tenant_id,
                connection.subscription_id,
            )
        connections[connection.connection_id] = connection
        self._write(connections, expected_revision=revision, snapshot=snapshot)
        return connection

    def delete(self, connection_id: str) -> SubscriptionConnection:
        connections, revision, snapshot = self._load_with_snapshot()
        key = str(connection_id or "").strip()
        connection = connections.get(key)
        if connection is None:
            folded = key.casefold()
            connection = next(
                (
                    candidate
                    for candidate in connections.values()
                    if candidate.connection_id.casefold() == folded
                ),
                None,
            )
        if connection is None:
            raise ConnectionNotFoundError(f"Subscription connection '{connection_id}' is not registered")
        del connections[connection.connection_id]
        self._write(connections, expected_revision=revision, snapshot=snapshot)
        return connection

    def delete_many(
        self,
        connection_ids: list[str],
        *,
        expected_revision: int,
        expected_snapshot: RegistrySnapshot | None = None,
    ) -> list[SubscriptionConnection]:
        """Delete connections atomically, optionally binding an earlier snapshot."""
        if any(not isinstance(value, str) for value in connection_ids):
            raise ValueError("connection IDs must be strings")
        normalized_ids = [value.strip().casefold() for value in connection_ids]
        if (
            not normalized_ids
            or any(not value for value in normalized_ids)
            or len(set(normalized_ids)) != len(normalized_ids)
        ):
            raise ValueError("connection IDs must be nonempty and distinct")
        connections, revision, snapshot = self._load_with_snapshot(require_unique_ids=True)
        if expected_revision != revision:
            raise RegistryConflictError(
                f"Registry revision {revision} does not match expected {expected_revision}; "
                "reload the connections and retry"
            )
        self._check_snapshot(expected_snapshot, revision, snapshot)
        by_id = {key.casefold(): key for key in connections}
        missing = [value for value in normalized_ids if value not in by_id]
        if missing:
            raise ConnectionNotFoundError("one or more connections are not registered")
        deleted = [connections.pop(by_id[value]) for value in normalized_ids]
        self._write(connections, expected_revision=revision, snapshot=snapshot)
        return deleted

    def metadata_for(self, connection: SubscriptionConnection) -> BusinessMetadata:
        return BusinessMetadata.from_mapping(connection.metadata.get("business") or {})

    def _read(self) -> dict[str, Any]:
        return self.store.read()

    def _write(
        self,
        connections: dict[str, SubscriptionConnection],
        *,
        expected_revision: int,
        snapshot: DocumentSnapshot,
    ) -> None:
        payload = {
            "version": REGISTRY_VERSION,
            "revision": expected_revision + 1,
            "connections": [
                serialize_registry_connection(connection)
                for _, connection in sorted(connections.items(), key=lambda item: item[0])
            ],
        }
        try:
            self.store.write(
                payload, expected_revision=expected_revision, snapshot=snapshot
            )
        except RegistryStoreConflictError as exc:
            raise RegistryConflictError(str(exc)) from exc


def check_subscription_free(
    connections: Iterable[SubscriptionConnection],
    connection_id: str,
    tenant_id: str,
    subscription_id: str,
) -> None:
    """Reject a second active connection for one subscription.

    Exposure closes patch findings from other connections on this guarantee.
    """
    wanted = (tenant_id.casefold(), subscription_id.casefold())
    for existing in connections:
        if (
            existing.connection_id != connection_id
            and existing.is_active
            and (existing.tenant_id.casefold(), existing.subscription_id.casefold()) == wanted
        ):
            raise DuplicateConnectionError(
                f"Subscription {subscription_id} is already onboarded as "
                f"'{existing.connection_id}'"
            )


def serialize_registry_connection(connection: SubscriptionConnection) -> dict[str, Any]:
    """Return the secret-safe representation used for registry writes."""
    row = connection.to_dict()
    credential = row.get("credential")
    if isinstance(credential, dict):
        credential.pop("client_secret", None)
        credential.pop("secret", None)
        credential["secret_ref"] = redact_reference(credential.get("secret_ref"))
    return row


__all__ = [
    "REGISTRY_VERSION",
    "ConnectionNotFoundError",
    "ConnectionRegistry",
    "DuplicateConnectionError",
    "RegistryConflictError",
    "RegistrySnapshot",
    "check_subscription_free",
    "serialize_registry_connection",
]
