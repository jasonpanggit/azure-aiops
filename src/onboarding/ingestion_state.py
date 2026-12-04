from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from storage.fs import is_onelake_uri, resolve_fs
from storage.locking import RunLock
from storage.onelake_documents import (
    DocumentConflictError,
    DocumentSnapshot,
    OneLakeDocumentStore,
)
from storage.renewing_run import RenewableLeaseGuard, renewing_run_lock


class StateStore:
    _guarded: Any = None
    _existed_before_guard: bool | None = None

    def __init__(self, root: str) -> None:
        self.root = str(root)
        self.fs, base = resolve_fs(str(root))
        self.path = f"{base}/state/state.json"
        self._guarded: tuple[
            OneLakeDocumentStore,
            DocumentSnapshot,
            RunLock,
            RunLock | RenewableLeaseGuard,
            Callable[[], None],
        ] | None = None
        self._existed_before_guard: bool | None = None

    @contextmanager
    def fenced(self, assert_lock_held: Callable[[], None]) -> Iterator[None]:
        """Fence remote state through the complete read-modify-write run."""
        if not is_onelake_uri(self.root):
            yield
            return
        name = "state/state.json"
        documents = OneLakeDocumentStore(self.root)
        assert_lock_held()
        snapshot = documents.read_snapshot(name)
        created = False
        if not snapshot.exists:
            self.fs.makedirs(self.path.rsplit("/", 1)[0], exist_ok=True)
            try:
                documents.create_only(name, {}, before_commit=assert_lock_held)
                created = True
            except DocumentConflictError:
                if not documents.read_snapshot(name).exists:
                    raise
        lock = RunLock(self.root, lock_document=name, create_if_missing=False)
        with renewing_run_lock(lock) as guard:
            assert_lock_held()
            snapshot = documents.read_snapshot(name)
            self._guarded = (documents, snapshot, lock, guard, assert_lock_held)
            self._existed_before_guard = not created
            try:
                yield
            finally:
                self._guarded = None
                self._existed_before_guard = None

    def existed_before_run(self) -> bool:
        """Report whether state existed before any lease placeholder."""
        if self._existed_before_guard is not None:
            return self._existed_before_guard
        return self.fs.exists(self.path)

    def load(self) -> dict[str, Any]:
        if self._guarded is not None:
            _documents, snapshot, _lock, guard, assert_lock_held = self._guarded
            assert_lock_held()
            guard.assert_held()
            return dict(snapshot.payload)
        if not self.fs.exists(self.path):
            return {}
        try:
            with self.fs.open(self.path, "rt") as handle:
                payload = json.loads(handle.read())
        except (OSError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def save(self, state: dict[str, Any]) -> None:
        if self._guarded is not None:
            documents, snapshot, lock, guard, assert_lock_held = self._guarded

            def assert_held() -> None:
                assert_lock_held()
                guard.assert_held()
                assert_lock_held()

            written = documents.replace_if_match(
                "state/state.json",
                state,
                expected_etag=snapshot.etag,
                destination_lease_id=lock.lease_id,
                before_commit=assert_held,
            )
            self._guarded = (documents, written, lock, guard, assert_lock_held)
            return
        content = json.dumps(state, indent=2, sort_keys=True) + "\n"
        parent = self.path.rsplit("/", 1)[0]
        self.fs.makedirs(parent, exist_ok=True)
        import uuid

        temporary = f"{parent}/.{self.path.rsplit('/', 1)[-1]}.{uuid.uuid4().hex}.tmp"
        with self.fs.open(temporary, "wt") as handle:
            handle.write(content)
        self.fs.mv(temporary, self.path)


def _atomic_text(path, content: str) -> None:
    """Local-disk atomic write helper, still used by callers that are
    guaranteed to operate on local paths only (e.g. the registry's file
    backend, run locks)."""
    import os
    import sys
    import uuid
    from pathlib import Path

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if sys.platform != "win32":
        path.parent.chmod(0o700)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)
