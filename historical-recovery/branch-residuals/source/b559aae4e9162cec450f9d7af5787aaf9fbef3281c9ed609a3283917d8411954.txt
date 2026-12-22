"""Durable admission and recovery for one Operations Copilot request."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from api.delegated_identity import (
    delegated_user_fingerprints_match,
    is_valid_delegated_user_fingerprint,
)
from api.scope import Scope
from storage.onelake_documents import DocumentConflictError

_LOGGER = logging.getLogger(__name__)
REQUEST_KEY_PATTERN = r"req-[0-9]{13}-[a-f0-9]{32}"
ADMISSION_WINDOW_SECONDS = 15 * 60
RECEIPT_TTL_SECONDS = 24 * 60 * 60
_CLOCK_SKEW_SECONDS = 60


class RequestReceiptUnavailable(RuntimeError):
    """Durable request admission or recovery could not be confirmed."""


class RequestAlreadyAccepted(RuntimeError):
    """An existing request key must never dispatch again."""


class RequestKeyExpired(ValueError):
    """A request key is invalid or outside the admission window."""


class RequestReceiptNotFound(LookupError):
    """The requested receipt is missing, expired, foreign, or out of scope."""


@runtime_checkable
class ReceiptDocuments(Protocol):
    """Document operations required for durable, cross-process admission."""

    def read_or_raise(self, name: str) -> dict[str, Any]: ...

    def create_only(self, name: str, payload: dict[str, Any]) -> object: ...

    def write(
        self, name: str, payload: dict[str, Any], *, expected_revision: int
    ) -> None: ...


class _Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    revision: int = Field(ge=1, le=2)
    request_key: str = Field(pattern=f"^{REQUEST_KEY_PATTERN}$")
    principal_subject: str = Field(min_length=1)
    delegated_user_sha256: str | None = None
    scope: dict[str, list[str]]
    request_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    accepted_at: float
    status: Literal[
        "accepted_outcome_unconfirmed", "completed", "rejected_before_admission"
    ]
    thread_id: str = Field(default="", pattern=r"^(?:thr-[a-f0-9]{32})?$")
    thread_revision: int = Field(default=0, ge=0)


def receipt_document_name(
    principal_subject: str,
    request_key: str,
    *,
    delegated_user_sha256: str | None = None,
) -> str:
    """Return a pseudonymous document path bound to one caller and key."""
    if not principal_subject:
        raise ValueError("A principal subject is required")
    if delegated_user_sha256 is not None and not is_valid_delegated_user_fingerprint(
        delegated_user_sha256
    ):
        raise ValueError("The delegated user fingerprint is invalid")
    identity = json.dumps(
        [principal_subject, delegated_user_sha256, request_key],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    return f"copilot-requests/{hashlib.sha256(identity).hexdigest()}.json"


class CopilotRequestStore:
    """Admit each caller's request key once and retain exact outcome metadata."""

    def __init__(
        self,
        documents: ReceiptDocuments | None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.documents = documents
        self._clock = clock

    def _admission_time(self, request_key: str) -> float:
        if re.fullmatch(REQUEST_KEY_PATTERN, request_key) is None:
            raise RequestKeyExpired("Invalid request key")
        now = self._clock()
        age = now - int(request_key.split("-")[1]) / 1000
        if not -_CLOCK_SKEW_SECONDS <= age <= ADMISSION_WINDOW_SECONDS:
            raise RequestKeyExpired(
                "The request key is outside the admission window; inspect the "
                "outcome before starting a new request"
            )
        return float(now)

    @staticmethod
    def _request_sha256(scope: Scope, payload: Mapping[str, Any]) -> str:
        encoded = json.dumps(
            {"scope": scope.to_dict(), "payload": payload},
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
        return hashlib.sha256(encoded).hexdigest()

    def _read(
        self,
        principal_subject: str,
        request_key: str,
        *,
        delegated_user_sha256: str | None,
        legacy_fence: bool = False,
    ) -> _Receipt | None:
        if self.documents is None:
            raise RequestReceiptUnavailable("Durable request admission is not configured")
        name = receipt_document_name(
            principal_subject,
            request_key,
            delegated_user_sha256=None if legacy_fence else delegated_user_sha256,
        )
        try:
            raw = self.documents.read_or_raise(name)
            if not raw:
                return None
            record = _Receipt.model_validate(raw)
            if record.principal_subject != principal_subject or record.request_key != request_key:
                raise ValueError("Request receipt identity does not match")
            if (
                record.delegated_user_sha256 is not None
                or delegated_user_sha256 is not None
            ) and not delegated_user_fingerprints_match(
                record.delegated_user_sha256, delegated_user_sha256
            ):
                if legacy_fence or (
                    delegated_user_sha256 is None
                    and record.delegated_user_sha256 is not None
                ):
                    return None
                raise ValueError("Request receipt owner does not match")
            issued_at = int(request_key.split("-")[1]) / 1000
            if not (
                issued_at - _CLOCK_SKEW_SECONDS
                <= record.accepted_at
                <= issued_at + ADMISSION_WINDOW_SECONDS
            ) or record.accepted_at > self._clock() + _CLOCK_SKEW_SECONDS:
                raise ValueError("Request receipt acceptance time is invalid")
            Scope.from_mapping(record.scope)
            if record.status == "completed":
                if record.revision != 2 or not record.thread_id or record.thread_revision < 1:
                    raise ValueError("Completed receipt lacks exact continuity")
            elif record.revision != 1 or record.thread_id or record.thread_revision:
                raise ValueError("Accepted receipt contains an invalid outcome")
            if legacy_fence and record.status != "accepted_outcome_unconfirmed":
                raise ValueError("Request admission fence is invalid")
            return record
        except Exception as exc:
            _LOGGER.warning("Copilot request receipt read unavailable", exc_info=True)
            raise RequestReceiptUnavailable("Request receipt storage is unavailable") from exc

    def _reserve_legacy_fence(self, record: _Receipt) -> None:
        if self.documents is None:
            raise RequestReceiptUnavailable("Durable request admission is not configured")
        if not is_valid_delegated_user_fingerprint(record.delegated_user_sha256):
            raise ValueError("The delegated user fingerprint is invalid")
        fence = record.model_copy(
            update={
                "revision": 1,
                "status": "accepted_outcome_unconfirmed",
                "thread_id": "",
                "thread_revision": 0,
            }
        )
        # Older unbound writers claim this path; older bound writers do not.
        try:
            self.documents.create_only(
                receipt_document_name(record.principal_subject, record.request_key),
                fence.model_dump(),
            )
        except DocumentConflictError as exc:
            raise RequestAlreadyAccepted("This request key is already in use") from exc
        except Exception as exc:
            _LOGGER.warning("Copilot request admission fence unavailable", exc_info=True)
            raise RequestReceiptUnavailable(
                "Request admission was not confirmed; inspect its outcome before retrying"
            ) from exc

    def accept(
        self,
        principal_subject: str,
        request_key: str,
        scope: Scope,
        payload: Mapping[str, Any],
        *,
        delegated_user_sha256: str | None = None,
    ) -> None:
        """Create an admission marker before dispatch; never replace a key."""
        now = self._admission_time(request_key)
        record = _Receipt(
            revision=1,
            request_key=request_key,
            principal_subject=principal_subject,
            delegated_user_sha256=delegated_user_sha256,
            scope=scope.to_dict(),
            request_sha256=self._request_sha256(scope, payload),
            accepted_at=now,
            status="accepted_outcome_unconfirmed",
        )
        if delegated_user_sha256 is not None:
            self._reserve_legacy_fence(record)
        existing = self._read(
            principal_subject,
            request_key,
            delegated_user_sha256=delegated_user_sha256,
        )
        if existing is not None:
            if existing.status == "rejected_before_admission":
                raise RequestAlreadyAccepted(
                    "This request key was rejected before admission and cannot be reused"
                )
            raise RequestAlreadyAccepted(
                "This request key was already accepted; inspect its receipt instead"
            )
        assert self.documents is not None
        try:
            self.documents.create_only(
                receipt_document_name(
                    principal_subject,
                    request_key,
                    delegated_user_sha256=delegated_user_sha256,
                ),
                record.model_dump(),
            )
        except DocumentConflictError as exc:
            raise RequestAlreadyAccepted(
                "This request key was already used; inspect its outcome instead"
            ) from exc
        except Exception as exc:
            _LOGGER.warning("Copilot request admission unavailable", exc_info=True)
            raise RequestReceiptUnavailable(
                "Request admission was not confirmed; inspect its outcome before retrying"
            ) from exc

    def reject_before_admission(
        self,
        principal_subject: str,
        request_key: str,
        scope: Scope,
        payload: Mapping[str, Any],
        *,
        delegated_user_sha256: str | None = None,
    ) -> None:
        """Fence a rejected key atomically against existing or future admission."""
        now = self._admission_time(request_key)
        if self.documents is None:
            raise RequestReceiptUnavailable("Durable request admission is not configured")
        record = _Receipt(
            revision=1,
            request_key=request_key,
            principal_subject=principal_subject,
            delegated_user_sha256=delegated_user_sha256,
            scope=scope.to_dict(),
            request_sha256=self._request_sha256(scope, payload),
            accepted_at=now,
            status="rejected_before_admission",
        )
        if delegated_user_sha256 is not None:
            self._reserve_legacy_fence(record)
        try:
            self.documents.create_only(
                receipt_document_name(
                    principal_subject,
                    request_key,
                    delegated_user_sha256=delegated_user_sha256,
                ),
                record.model_dump(),
            )
        except DocumentConflictError as exc:
            raise RequestAlreadyAccepted("This request key is already in use") from exc
        except Exception as exc:
            _LOGGER.warning("Copilot request rejection unavailable", exc_info=True)
            raise RequestReceiptUnavailable(
                "The request rejection could not be confirmed"
            ) from exc

    def complete(
        self,
        principal_subject: str,
        request_key: str,
        scope: Scope,
        *,
        thread_id: str,
        thread_revision: int,
        delegated_user_sha256: str | None = None,
    ) -> None:
        """Commit a reference to the actual retained result, not a cached answer."""
        record = self._read(
            principal_subject,
            request_key,
            delegated_user_sha256=delegated_user_sha256,
        )
        if (
            record is None
            or record.scope != scope.to_dict()
            or record.status != "accepted_outcome_unconfirmed"
            or record.revision != 1
        ):
            raise RequestReceiptUnavailable("The accepted request marker cannot be confirmed")
        assert self.documents is not None
        try:
            completed = _Receipt.model_validate(
                {
                    **record.model_dump(),
                    "revision": 2,
                    "status": "completed",
                    "thread_id": thread_id,
                    "thread_revision": thread_revision,
                }
            )
            if not completed.thread_id or completed.thread_revision < 1:
                raise ValueError("The completed result has no exact retained revision")
            self.documents.write(
                receipt_document_name(
                    principal_subject,
                    request_key,
                    delegated_user_sha256=delegated_user_sha256,
                ),
                completed.model_dump(),
                expected_revision=1,
            )
        except Exception as exc:
            _LOGGER.warning("Copilot request completion unavailable", exc_info=True)
            raise RequestReceiptUnavailable(
                "The result receipt could not be confirmed; inspect retained history "
                "and do not redispatch this key"
            ) from exc

    def read(
        self,
        principal_subject: str,
        request_key: str,
        scope: Scope,
        *,
        delegated_user_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Return authorized receipt metadata without renewing or dispatching work."""
        if re.fullmatch(REQUEST_KEY_PATTERN, request_key) is None:
            raise RequestReceiptNotFound()
        record = self._read(
            principal_subject,
            request_key,
            delegated_user_sha256=delegated_user_sha256,
        )
        if record is None and delegated_user_sha256 is not None:
            record = self._read(
                principal_subject,
                request_key,
                delegated_user_sha256=delegated_user_sha256,
                legacy_fence=True,
            )
        if (
            record is None
            or record.scope != scope.to_dict()
            or self._clock() - record.accepted_at > RECEIPT_TTL_SECONDS
        ):
            raise RequestReceiptNotFound()
        return {
            "request_key": request_key,
            "status": record.status,
            "durability": "durable",
            "thread_id": record.thread_id,
            "thread_revision": record.thread_revision,
        }
