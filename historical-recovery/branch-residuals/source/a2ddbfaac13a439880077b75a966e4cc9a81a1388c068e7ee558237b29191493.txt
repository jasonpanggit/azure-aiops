"""Document namespaces for legacy and delegated investigation owners."""

from __future__ import annotations

from api.delegated_identity import is_valid_delegated_user_fingerprint


def _namespace(delegated_user_sha256: str | None) -> str:
    if delegated_user_sha256 is None:
        return ""
    if not is_valid_delegated_user_fingerprint(delegated_user_sha256):
        raise ValueError("delegated user fingerprint is invalid")
    return "delegated/"


def thread_document_name(
    thread_id: str, *, delegated_user_sha256: str | None = None
) -> str:
    """Return the document path for a legacy or user-bound thread."""
    return f"threads/{_namespace(delegated_user_sha256)}{thread_id}.json"


def ledger_document_name(
    ledger_id: str, *, delegated_user_sha256: str | None = None
) -> str:
    """Return the document path for a legacy or user-bound ledger."""
    return f"ledgers/{_namespace(delegated_user_sha256)}{ledger_id}.json"
