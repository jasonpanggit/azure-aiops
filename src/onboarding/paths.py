"""Shared paths for connection-scoped ingestion datasets."""

from __future__ import annotations

from pathlib import Path

from storage.fs import join_root


def connection_dataset_root(root: str | Path, connection_id: str) -> str:
    """Resolve the same per-connection root for ingestion and its readers."""
    identifier = "".join(
        char if char.isalnum() or char in "-_" else "-"
        for char in str(connection_id)
    ).strip("-")
    if not identifier:
        raise ValueError("connection_id must produce a nonempty dataset path")
    if not str(root).strip():
        raise ValueError("connection dataset root is required")
    return join_root(str(root), "connections", identifier)
