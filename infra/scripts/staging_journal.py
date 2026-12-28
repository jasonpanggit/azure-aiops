"""Host-local interlock for cooperating deployment wrappers."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import pwd
import stat
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

NAME = ".aiops-api-staging"
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_RECORD = "journal.json"
_LIMIT = 16384


class JournalError(RuntimeError):
    """The staging journal does not permit an operation."""


def account_home() -> Path:
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _verify(info: os.stat_result, *, directory: bool = False) -> None:
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    mode = 0o700 if directory else 0o600
    if not valid or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != mode:
        raise JournalError("unsafe staging journal ownership, file type, or mode")


def _find(path: Path, *, directory: bool = False) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    _verify(info, directory=directory)
    return True


def lock_path() -> Path | None:
    home = account_home()
    if not home.is_absolute():
        raise JournalError("staging account home is not an absolute path")
    anchor = home / f"{NAME}.lock"
    anchored = _find(anchor)
    present = _find(home / NAME, directory=True)
    if not anchored and not present:
        return None
    if anchored != present:
        raise JournalError("staging journal or commissioning lock is missing; reconcile on the deployment host")
    if home != home.resolve():
        raise JournalError("staging account home is not canonical")
    info = home.stat()
    if info.st_uid != os.getuid() or not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022:
        raise JournalError("staging account home is not protected")
    return anchor


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise JournalError("duplicate staging journal key")
        result[key] = value
    return result


class Journal:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.state = directory / "terraform.tfstate"

    def read(self) -> dict[str, object] | None:
        with os.fdopen(os.open(self.directory / _RECORD, _READ_FLAGS), "rb") as stream:
            _verify(os.fstat(stream.fileno()))
            raw = stream.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise JournalError("staging journal exceeds size limit")
        try:
            data = json.loads(raw, object_pairs_hook=_unique)
        except (ValueError, RecursionError) as exc:
            raise JournalError("invalid staging journal JSON") from exc
        if not isinstance(data, dict) or set(data) != {"version", "pending"} or type(data["version"]) is not int or data["version"] != 1:
            raise JournalError("invalid staging journal")
        pending = data["pending"]
        if pending is None:
            return None
        if not isinstance(pending, dict):
            raise JournalError("invalid pending staging journal")
        return pending

    def require_idle(self) -> None:
        if self.read() is not None:
            raise JournalError("isolated staging is pending; separately authorized operator reconciliation is required")

    def state_hash(self) -> str:
        with os.fdopen(os.open(self.state, _READ_FLAGS), "rb") as stream:
            _verify(os.fstat(stream.fileno()))
            return hashlib.file_digest(stream, "sha256").hexdigest()

    def mark_pending(self, pending: dict[str, object]) -> None:
        self.require_idle()
        raw = json.dumps({"version": 1, "pending": pending}, sort_keys=True).encode("utf-8") + b"\n"
        if len(raw) > _LIMIT:
            raise JournalError("pending staging journal exceeds size limit")
        with tempfile.NamedTemporaryFile(dir=self.directory, prefix=".pending-", delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(temporary, self.directory / _RECORD)
                descriptor = os.open(self.directory, _READ_FLAGS | os.O_DIRECTORY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            finally:
                temporary.unlink(missing_ok=True)
        if self.read() != pending:
            raise JournalError("pending staging journal readback did not match")


def _lock(descriptor: int, anchor: Path) -> Journal:
    info = os.fstat(descriptor)
    _verify(info)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise JournalError("another deployment wrapper holds the staging lock") from exc
    if lock_path() != anchor or not os.path.samestat(info, anchor.lstat()):
        raise JournalError("staging lock changed during acquisition")
    return Journal(anchor.parent / NAME)


@contextmanager
def locked_journal() -> Iterator[Journal]:
    anchor = lock_path()
    if anchor is None:
        raise JournalError("the designated deployment host has no commissioned staging journal")
    descriptor = os.open(anchor, _READ_FLAGS)
    try:
        yield _lock(descriptor, anchor)
    finally:
        os.close(descriptor)


def main(arguments: list[str]) -> int:
    try:
        if arguments == ["locate"]:
            anchor = lock_path()
            if anchor is not None:
                print(anchor)
        elif arguments == ["require-idle"]:
            anchor = lock_path()
            if anchor is None:
                raise JournalError("staging lock became unavailable")
            # FD 9 belongs to the invoking shell and remains locked after this helper exits.
            _lock(9, anchor).require_idle()
        elif arguments == ["status"]:
            with locked_journal() as journal:
                print(json.dumps({"pending": journal.read()}, sort_keys=True))
        else:
            raise JournalError("unknown staging journal command")
    except (JournalError, OSError, ValueError, KeyError) as exc:
        message = str(exc) if isinstance(exc, JournalError) else "cannot read or lock the staging journal"
        print(f"deploy: {message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
