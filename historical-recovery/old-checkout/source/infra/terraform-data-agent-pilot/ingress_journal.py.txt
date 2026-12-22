"""Encrypted receipt journal over an explicitly injected durable CAS backend."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict
from typing import Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from ingress_control import AppTarget, Outcome, Receipt

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_MAGIC = b"PAJ1"
_MAX_RECORD_BYTES = 32768


class JournalBackend(Protocol):
    """Linearizable durable CAS for one fixed target and operator window.

    Implementations must not silently return an old or deleted record as
    current. An empty version is valid only for a verified new journal.
    """

    def load(self) -> tuple[str | None, bytes | None]:
        """Return the latest durable version and ciphertext, or a verified empty journal."""
        ...

    def compare_and_set(self, expected: str | None, value: bytes) -> str:
        """Durably store ciphertext only if the current version equals expected."""
        ...


class JournalError(RuntimeError):
    """The journal is unavailable, unauthenticated, stale or invalid."""


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate journal field")
        result[key] = value
    return result


def _aad(target: AppTarget, manifest_hash: str) -> bytes:
    return json.dumps(
        {"manifest_sha256": manifest_hash, "target": asdict(target)},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def _version_valid(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 1024
        and all(33 <= ord(character) <= 126 for character in value)
    )


class EncryptedJournal:
    """Encrypt and authenticate receipts; durability depends on the injected backend."""

    def __init__(
        self, target: AppTarget, manifest_sha256: str, *, key: bytes, backend: JournalBackend
    ) -> None:
        if (
            not isinstance(manifest_sha256, str)
            or _SHA256.fullmatch(manifest_sha256) is None
            or not isinstance(key, bytes)
            or len(key) != 32
        ):
            raise ValueError("Invalid pilot journal configuration")
        self._target = target
        self._aad = _aad(target, manifest_sha256)
        self._cipher = AESGCM(key)
        self._backend = backend
        self._version: str | None = None
        self.latest: Receipt | None = None
        try:
            version, value = backend.load()
            if (version is None) != (value is None) or (
                version is not None and not _version_valid(version)
            ):
                raise ValueError("Invalid journal version")
            if value is not None:
                self.latest = self._decode(value)
            self._version = version
        except Exception:  # noqa: BLE001
            raise JournalError("Pilot ingress journal load failed") from None

    def _decode(self, value: bytes) -> Receipt:
        if (
            not isinstance(value, bytes)
            or len(value) > _MAX_RECORD_BYTES
            or len(value) < len(_MAGIC) + 12 + 16
            or not value.startswith(_MAGIC)
        ):
            raise ValueError("Invalid encrypted journal record")
        plaintext = self._cipher.decrypt(value[4:16], value[16:], self._aad)
        fields = json.loads(plaintext, object_pairs_hook=_unique_pairs)
        expected = {
            "resource_id", "target", "action", "outcome", "operation_terminal",
            "terminal_result", "writes_blocked", "verification_pending",
            "operation_url", "polling_header", "retry_after_seconds",
        }
        if not isinstance(fields, dict) or set(fields) != expected or not isinstance(fields["target"], dict):
            raise ValueError("Invalid receipt fields")
        if fields["target"] != asdict(self._target):
            raise ValueError("Journal target mismatch")
        fields["target"] = self._target
        fields["outcome"] = Outcome(fields["outcome"])
        return Receipt(**fields)

    def record(self, receipt: Receipt) -> None:
        """Persist a receipt using authenticated encryption and one durable CAS."""
        try:
            if type(receipt) is not Receipt or receipt.target != self._target:
                raise ValueError("Receipt target mismatch")
            plaintext = json.dumps(asdict(receipt), sort_keys=True, separators=(",", ":")).encode()
            nonce = os.urandom(12)
            value = _MAGIC + nonce + self._cipher.encrypt(nonce, plaintext, self._aad)
            if len(value) > _MAX_RECORD_BYTES:
                raise ValueError("Journal record too large")
            version = self._backend.compare_and_set(self._version, value)
            if not _version_valid(version) or version == self._version:
                raise ValueError("Invalid journal version")
            self._version = version
            self.latest = receipt
        except Exception:  # noqa: BLE001
            raise JournalError("Pilot ingress journal write failed") from None
