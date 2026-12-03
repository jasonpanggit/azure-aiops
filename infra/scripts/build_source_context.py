"""Create and apply an explicit, hash-bound overlay for an image build context."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath
from typing import Any

_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_ROOT_FILES = frozenset({
    ".dockerignore",
    "Dockerfile",
    "Dockerfile.mcp",
    "Dockerfile.azure-mcp",
    "pyproject.toml",
    "uv.lock",
    "arg.config.deploy.yaml",
    "fabric.config.deploy.yaml",
})
_SOURCE_DIRS = frozenset({"src", "scripts", "skills", "web"})
_PROTECTED_SUFFIXES = (".key", ".pem", ".p12", ".pfx", ".tfvars", ".tfvars.json")


class ContextError(ValueError):
    """The proposed build context is unsafe or no longer matches its manifest."""


def _git(root: Path, *arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", "-C", str(root), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )
    if check and result.returncode:
        raise ContextError(f"Git failed while resolving build source ({arguments[0]})")
    return result


def _head(root: Path) -> str:
    commit = _git(root, "rev-parse", "--verify", "HEAD^{commit}").stdout.strip()
    if not _COMMIT.fullmatch(commit):
        raise ContextError("Git returned an invalid HEAD commit")
    return commit


def _path(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "\\" in value
        or any(ord(char) < 32 for char in value)
    ):
        raise ContextError("Build source path is invalid")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or str(path) != value
        or any(part in {"", ".", "..", ".git"} for part in path.parts)
        or len(value) > 4096
    ):
        raise ContextError(f"Build source path is not a normalized relative path: {value!r}")
    if value not in _ROOT_FILES and (
        len(path.parts) < 2 or path.parts[0] not in _SOURCE_DIRS
    ):
        raise ContextError(f"Build source path is outside the image source trees: {value!r}")
    name = path.name.casefold()
    if (
        name == ".env"
        or name.startswith((".env.", "terraform.tfstate"))
        or name.endswith(".env")
        or name == ".npmrc"
        or name.endswith(_PROTECTED_SUFFIXES)
    ):
        raise ContextError(f"Protected configuration cannot be a build overlay: {value!r}")
    return value


def _not_ignored(root: Path, path: str) -> None:
    result = _git(root, "check-ignore", "--no-index", "--quiet", "--", path, check=False)
    if result.returncode == 0:
        raise ContextError(f"Ignored files cannot be included in a build overlay: {path!r}")
    if result.returncode != 1:
        raise ContextError("Git could not check the build overlay against ignore rules")


def _regular_file_in_commit(root: Path, commit: str, path: str) -> bool:
    result = _git(root, "ls-tree", "-z", commit, "--", path)
    if not result.stdout:
        return False
    records = result.stdout.rstrip("\0").split("\0")
    if len(records) != 1 or "\t" not in records[0]:
        raise ContextError(f"Base commit entry is invalid: {path!r}")
    metadata, actual_path = records[0].split("\t", 1)
    mode, kind, _ = metadata.split(" ", 2)
    if actual_path != path or kind != "blob" or mode not in {"100644", "100755"}:
        raise ContextError(f"Base commit entry is not a regular file: {path!r}")
    return True


def _source_is_absent(root: Path, path: str) -> bool:
    parts = PurePosixPath(path).parts
    descriptors: list[int] = []
    try:
        current = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptors.append(current)
        for component in parts[:-1]:
            try:
                current = os.open(
                    component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current
                )
            except FileNotFoundError:
                return True
            descriptors.append(current)
        try:
            os.stat(parts[-1], dir_fd=current, follow_symlinks=False)
        except FileNotFoundError:
            return True
        return False
    except OSError as error:
        raise ContextError(f"Cannot safely inspect build source: {path!r}") from error
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _read_source(root: Path, path: str) -> tuple[bytes, int]:
    """Read a regular source file without following any symlink component."""
    parts = PurePosixPath(path).parts
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    descriptors: list[int] = []
    try:
        current = os.open(root, directory_flags)
        descriptors.append(current)
        for component in parts[:-1]:
            current = os.open(component, directory_flags, dir_fd=current)
            descriptors.append(current)
        source = os.open(parts[-1], file_flags, dir_fd=current)
        descriptors.append(source)
        before = os.fstat(source)
        if not stat.S_ISREG(before.st_mode):
            raise ContextError(f"Build source is not a regular file: {path!r}")
        with os.fdopen(os.dup(source), "rb") as stream:
            content = stream.read()
        after = os.fstat(source)
        if (
            before.st_ino != after.st_ino
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_mode != after.st_mode
            or len(content) != after.st_size
        ):
            raise ContextError(f"Build source changed while it was read: {path!r}")
        return content, stat.S_IMODE(after.st_mode)
    except OSError as error:
        raise ContextError(f"Cannot safely read build source: {path!r}") from error
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def create_manifest(root: Path, paths: list[str]) -> dict[str, Any]:
    """Capture selected source bytes and executable modes against the current commit."""
    if not paths or len(paths) > 4096:
        raise ContextError("A build overlay must select between 1 and 4096 files")
    commit = _head(root)
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for candidate in paths:
        path = _path(candidate)
        if path in seen:
            raise ContextError(f"Build source path is duplicated: {path!r}")
        seen.add(path)
        _not_ignored(root, path)
        if _source_is_absent(root, path):
            if not _regular_file_in_commit(root, commit, path):
                raise ContextError(f"Deleted build source is absent from the base commit: {path!r}")
            entries.append({"path": path, "action": "delete"})
            continue
        content, mode = _read_source(root, path)
        entries.append({
            "path": path,
            "action": "write",
            "sha256": hashlib.sha256(content).hexdigest(),
            "executable": bool(mode & 0o111),
        })
    if _head(root) != commit:
        raise ContextError("HEAD changed while the build manifest was created")
    return {"version": 1, "base_commit": commit, "files": sorted(entries, key=lambda x: x["path"])}


def _manifest_entries(manifest: Any) -> tuple[str, list[dict[str, Any]]]:
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"version", "base_commit", "files"}
        or type(manifest["version"]) is not int
        or manifest["version"] != 1
        or not isinstance(manifest["base_commit"], str)
        or not _COMMIT.fullmatch(manifest["base_commit"])
        or not isinstance(manifest["files"], list)
        or not 1 <= len(manifest["files"]) <= 4096
    ):
        raise ContextError("Build source manifest has an invalid envelope")
    seen: set[str] = set()
    entries: list[dict[str, Any]] = []
    for entry in manifest["files"]:
        if not isinstance(entry, dict):
            raise ContextError("Build source manifest has an invalid file entry")
        path = _path(entry.get("path"))
        if path in seen:
            raise ContextError(f"Build source path is duplicated: {path!r}")
        seen.add(path)
        action = entry.get("action")
        if action == "delete":
            if set(entry) != {"path", "action"}:
                raise ContextError(f"Deletion entry is invalid: {path!r}")
        elif action == "write":
            if (
                set(entry) != {"path", "action", "sha256", "executable"}
                or not isinstance(entry["sha256"], str)
                or not _SHA256.fullmatch(entry["sha256"])
                or type(entry["executable"]) is not bool
            ):
                raise ContextError(f"Write entry is invalid: {path!r}")
        else:
            raise ContextError(f"Build source action is invalid: {path!r}")
        entries.append(entry)
    return manifest["base_commit"], entries


def _stage_target(stage: Path, path: str, *, create_parents: bool) -> Path:
    parts = PurePosixPath(path).parts
    parent = stage
    for part in parts[:-1]:
        parent = parent / part
        if not parent.exists() and create_parents:
            parent.mkdir()
        if parent.is_symlink() or not parent.is_dir():
            raise ContextError(f"Build context has an unsafe parent for {path!r}")
    target = parent / parts[-1]
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ContextError(f"Build context has an unsafe target for {path!r}")
    return target


def _archive_base(root: Path, stage: Path, commit: str) -> None:
    top_level = set(_git(root, "ls-tree", "--name-only", commit).stdout.splitlines())
    paths = sorted((_ROOT_FILES | _SOURCE_DIRS) & top_level)
    if not paths:
        raise ContextError("Base commit contains no recognized image source")
    process = subprocess.Popen(
        ["git", "-C", str(root), "archive", commit, "--", *paths],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdout is not None
    assert process.stderr is not None
    try:
        with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
            for member in archive:
                if member.isdir():
                    continue
                path = member.name
                parsed = PurePosixPath(path)
                if (
                    not member.isfile()
                    or parsed.is_absolute()
                    or str(parsed) != path
                    or any(part in {"", ".", "..", ".git"} for part in parsed.parts)
                    or any(ord(char) < 32 for char in path)
                    or not (
                        path in _ROOT_FILES
                        or (len(parsed.parts) > 1 and parsed.parts[0] in _SOURCE_DIRS)
                    )
                ):
                    raise ContextError(f"Base archive contains an unsafe entry: {path!r}")
                target = _stage_target(stage, path, create_parents=True)
                source = archive.extractfile(member)
                if source is None:
                    raise ContextError(f"Cannot read base archive entry: {path!r}")
                with target.open("xb") as destination, source:
                    shutil.copyfileobj(source, destination)
                target.chmod(0o755 if member.mode & 0o111 else 0o644)
    finally:
        process.stdout.close()
        errors = process.stderr.read()
        process.stderr.close()
        status = process.wait()
    if status:
        raise ContextError(f"Git could not archive the base build source: {errors.decode(errors='replace')}")


def apply_manifest(root: Path, stage: Path, manifest: Any, archive_commit: str) -> None:
    """Apply a reviewed overlay to a private archive of the exact base commit."""
    commit, entries = _manifest_entries(manifest)
    if commit != archive_commit or _head(root) != commit:
        raise ContextError("Build manifest, archive, and current HEAD must name the same commit")
    if stage.is_symlink() or not stage.is_dir():
        raise ContextError("Build context must be a non-symlink directory")
    if stage.resolve() == root.resolve() or stage.resolve().is_relative_to(root.resolve()):
        raise ContextError("Build context must be outside the source checkout")

    for entry in entries:
        path = entry["path"]
        _not_ignored(root, path)
        target = _stage_target(stage, path, create_parents=entry["action"] == "write")
        if entry["action"] == "delete":
            if not _source_is_absent(root, path):
                raise ContextError(f"Deleted build source has reappeared: {path!r}")
            if not _regular_file_in_commit(root, commit, path) or not target.is_file():
                raise ContextError(f"Deleted build source is absent from the archive: {path!r}")
            target.unlink()
            continue
        content, mode = _read_source(root, path)
        executable = bool(mode & 0o111)
        if hashlib.sha256(content).hexdigest() != entry["sha256"] or executable != entry["executable"]:
            raise ContextError(f"Build source no longer matches the reviewed manifest: {path!r}")
        target.write_bytes(content)
        target.chmod(0o755 if executable else 0o644)
    if _head(root) != commit:
        raise ContextError("HEAD changed while the build context was prepared")


def context_digest(stage: Path) -> str:
    """Hash staged entry types, paths, modes, and file contents."""
    digest = hashlib.sha256()
    for path in sorted(stage.rglob("*")):
        if path.is_symlink():
            raise ContextError("Build context contains a symlink")
        relative = path.relative_to(stage).as_posix()
        name = relative.encode()
        if path.is_dir():
            digest.update(b"D")
            mode = stat.S_IMODE(path.stat().st_mode)
            content_hash = b""
        elif path.is_file():
            digest.update(b"F")
            content, mode = _read_source(stage, relative)
            content_hash = hashlib.sha256(content).digest()
        else:
            raise ContextError("Build context contains a non-regular file")
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(mode.to_bytes(4, "big"))
        digest.update(content_hash)
    return digest.hexdigest()


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ContextError(f"Duplicate key in build source manifest: {key!r}")
        result[key] = value
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    create = subcommands.add_parser("create", help="Capture an explicit source overlay")
    create.add_argument("--root", type=Path, required=True)
    create.add_argument("--output", type=Path, required=True)
    create.add_argument("paths", nargs="+")
    prepare = subcommands.add_parser("prepare", help="Stage a captured overlay over its Git base")
    prepare.add_argument("--root", type=Path, required=True)
    prepare.add_argument("--stage", type=Path, required=True)
    prepare.add_argument("--manifest", type=Path, required=True)
    fingerprint = subcommands.add_parser("fingerprint", help="Check a staged build context")
    fingerprint.add_argument("--stage", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            root = args.root.resolve(strict=True)
            manifest = create_manifest(root, args.paths)
            descriptor = os.open(
                args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(manifest, stream, indent=2, sort_keys=True)
                stream.write("\n")
        elif args.command == "prepare":
            root = args.root.resolve(strict=True)
            with args.manifest.open(encoding="utf-8") as stream:
                manifest = json.load(stream, object_pairs_hook=_unique_pairs)
            commit, _ = _manifest_entries(manifest)
            if _head(root) != commit:
                raise ContextError("Build manifest does not match the current HEAD")
            stage = args.stage
            if stage.is_symlink() or not stage.is_dir() or any(stage.iterdir()):
                raise ContextError("Build context must be a new, empty, non-symlink directory")
            if stage.resolve() == root or stage.resolve().is_relative_to(root):
                raise ContextError("Build context must be outside the source checkout")
            _archive_base(root, stage, commit)
            apply_manifest(root, stage, manifest, commit)
            print(context_digest(stage))
        else:
            if args.stage.is_symlink() or not args.stage.is_dir():
                raise ContextError("Build context must be a non-symlink directory")
            print(context_digest(args.stage))
    except (ContextError, OSError, json.JSONDecodeError, tarfile.TarError) as error:
        print(f"build source context: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
